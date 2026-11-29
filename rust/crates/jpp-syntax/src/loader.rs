//! Resolve leading relative imports into one program for the existing core.
//! No second interpreter: dependency declarations precede the entry file.
use crate::{
    Diagnostic,
    ast::{Program, Span, Statement},
    lexer::{self, Kind},
    parser,
};
use std::{
    collections::{HashMap, HashSet},
    fs,
    path::{Path, PathBuf},
};

pub struct SourceFile {
    pub path: PathBuf,
    pub text: String,
    pub offset: usize,
}

pub struct LoadedProgram {
    pub program: Program,
    pub sources: Vec<SourceFile>,
}

impl LoadedProgram {
    pub fn render(&self, diagnostic: &Diagnostic) -> String {
        render(&self.sources, diagnostic)
    }

    /// 全程序偏移 → 所在文件与文件内的行、列、字节区间（步 9a 机读诊断用）。
    /// 行列口径与 [`Diagnostic::render`] 相同：行从 1 起，列按字符从 1 起。
    pub fn locate(&self, span: Span) -> Option<Location> {
        let file = self
            .sources
            .iter()
            .find(|f| span.start >= f.offset && span.start <= f.offset + f.text.len())?;
        let src = &file.text;
        let start = (span.start - file.offset).min(src.len());
        let end = span
            .end
            .saturating_sub(file.offset)
            .min(src.len())
            .max(start);
        let line_start = src[..start].rfind('\n').map_or(0, |p| p + 1);
        Some(Location {
            file: file.path.to_string_lossy().into_owned(),
            line: src[..start].bytes().filter(|b| *b == b'\n').count() + 1,
            col: src[line_start..start].chars().count() + 1,
            start,
            end,
        })
    }
}

/// 诊断在源文件里的位置（文件内字节偏移）。
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Location {
    pub file: String,
    pub line: usize,
    pub col: usize,
    pub start: usize,
    pub end: usize,
}

fn render(sources: &[SourceFile], d: &Diagnostic) -> String {
    if let Some(file) = sources
        .iter()
        .find(|f| d.span.start >= f.offset && d.span.start <= f.offset + f.text.len())
    {
        Diagnostic::new(
            d.message.clone(),
            Span {
                start: d.span.start - file.offset,
                end: d.span.end.saturating_sub(file.offset).min(file.text.len()),
            },
        )
        .render(&file.path.to_string_lossy(), &file.text)
    } else {
        format!("{} (source offset {})", d.message, d.span.start)
    }
}

/// 标准库文件判据（B0630；`jpp::store::bank::versions_of` 同用这一条）：最靠近文件的名为 `lib` 的祖先目录之下返回
/// （相对 `lib/` 的路径, 是否在 `lib/bank/` 下），不在 lib 下返回 `None`。
pub fn lib_rel(path: &Path) -> Option<(PathBuf, bool)> {
    let comps: Vec<_> = path.components().collect();
    let li = comps
        .iter()
        .rposition(|c| c.as_os_str() == "lib")
        .filter(|i| *i + 1 < comps.len())?;
    let rel: PathBuf = comps[li + 1..].iter().collect();
    let bank = rel
        .components()
        .next()
        .is_some_and(|c| c.as_os_str() == "bank");
    Some((rel, bank))
}

pub fn load(path: &Path) -> Result<LoadedProgram, String> {
    load_entry(path, &mut Loader::default())
}

/// Load one resident and all of its relative imports, preserving source spans.
pub fn load_resident(path: &Path) -> Result<(String, Vec<String>, LoadedProgram), String> {
    let mut loader = Loader {
        resident_entry: true,
        ..Default::default()
    };
    let loaded = load_entry(path, &mut loader)?;
    let (name, triggers) = loader.resident.take().expect("resident entry parsed");
    Ok((name, triggers, loaded))
}

fn load_entry(path: &Path, loader: &mut Loader) -> Result<LoadedProgram, String> {
    let mut program = loader.visit(path, true)?.expect("entry is loaded once");
    loader.statements.append(&mut program.body.statements);
    program.body.statements = std::mem::take(&mut loader.statements);
    // B0630：lib 文件（`lib/` 之下、不在 `lib/bank/` 下）的区间，结构化站点表据此标 lib 定义
    program.lib_ranges = loader
        .sources
        .iter()
        .filter(|f| matches!(lib_rel(&f.path), Some((_, false))))
        .map(|f| (f.offset, f.offset + f.text.len()))
        .collect();
    Ok(LoadedProgram {
        program,
        sources: std::mem::take(&mut loader.sources),
    })
}

#[derive(Default)]
struct Loader {
    resident_entry: bool,
    resident: Option<(String, Vec<String>)>,
    sources: Vec<SourceFile>,
    active: Vec<PathBuf>,
    done: HashSet<PathBuf>,
    names: HashMap<String, PathBuf>,
    statements: Vec<Statement>,
    offset: usize,
}

impl Loader {
    fn visit(&mut self, path: &Path, entry: bool) -> Result<Option<Program>, String> {
        let path = fs::canonicalize(path).map_err(|e| format!("{}: {e}", path.display()))?;
        if self.active.contains(&path) {
            return Err(format!(
                "import cycle: {} -> {}",
                self.active
                    .iter()
                    .map(|p| p.display().to_string())
                    .collect::<Vec<_>>()
                    .join(" -> "),
                path.display()
            ));
        }
        if self.done.contains(&path) {
            return Ok(None);
        }
        let text = fs::read_to_string(&path).map_err(|e| format!("{}: {e}", path.display()))?;
        let mut tokens = lexer::lex(&text).map_err(|e| e.render(&path.to_string_lossy(), &text))?;
        let offset = self.offset;
        self.offset += text.len() + 1;
        self.sources.push(SourceFile {
            path: path.clone(),
            text,
            offset,
        });
        for t in &mut tokens {
            t.span.start += offset;
            t.span.end += offset;
        }
        let mut imports = Vec::new();
        let mut cursor = 0;
        while matches!(&tokens[cursor].kind, Kind::Name(n) if n == "import") {
            let span = tokens[cursor].span;
            let imported = match tokens.get(cursor + 1).map(|t| &t.kind) {
                Some(Kind::Text(s)) if !s.is_empty() => s.clone(),
                _ => {
                    return Err(render(
                        &self.sources,
                        &Diagnostic::new("import requires a quoted relative file path", span),
                    ));
                }
            };
            if !matches!(tokens.get(cursor + 2).map(|t| &t.kind), Some(Kind::Symbol(s)) if s == ";")
            {
                return Err(render(
                    &self.sources,
                    &Diagnostic::new("expected ';' after import", span),
                ));
            }
            if Path::new(&imported).is_absolute() {
                return Err(render(
                    &self.sources,
                    &Diagnostic::new("use a relative import path", span),
                ));
            }
            imports.push((imported, span));
            cursor += 3;
        }
        let tokens = tokens.split_off(cursor);
        let mut parsed = if entry && (self.resident_entry || parser::is_resident(&tokens)) {
            parser::parse_resident(tokens).map(|(name, triggers, program)| {
                self.resident = Some((name, triggers));
                program
            })
        } else {
            parser::parse_tokens(tokens)
        }
        .map_err(|e| render(&self.sources, &e))?;
        if !entry
            && (parsed.budget.is_some()
                || parsed.body.result.is_some()
                || parsed
                    .body
                    .statements
                    .iter()
                    .any(|s| matches!(s, Statement::Expression(_))))
        {
            return Err(render(
                &self.sources,
                &Diagnostic::new(
                    "a library contains declarations; put the budget and result in the entry file",
                    parsed.body.span,
                ),
            ));
        }
        self.active.push(path.clone());
        for (relative, span) in imports {
            self.visit(&path.parent().unwrap().join(relative), false)
                .map_err(|e| {
                    format!(
                        "{}\n{e}",
                        render(
                            &self.sources,
                            &Diagnostic::new("while resolving this import", span)
                        )
                    )
                })?;
        }
        self.active.pop();
        for statement in &parsed.body.statements {
            let (name, span) = match statement {
                Statement::Let { name, span, .. } | Statement::Function { name, span, .. } => {
                    (name, *span)
                }
                _ => continue,
            };
            if let Some(previous) = self.names.get(name) {
                if previous != &path {
                    return Err(render(
                        &self.sources,
                        &Diagnostic::new(
                            format!(
                                "imported name '{name}' already declared in {}",
                                previous.display()
                            ),
                            span,
                        ),
                    ));
                }
            }
            self.names.insert(name.clone(), path.clone());
        }
        self.done.insert(path);
        if entry {
            Ok(Some(parsed))
        } else {
            self.statements.append(&mut parsed.body.statements);
            Ok(None)
        }
    }
}
