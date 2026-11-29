//! Disposable, private SQLite index for the CLI's ledger directory.
//!
//! Each run hashes every source file, then re-decodes only files whose content changed.
//! Candidates are kept per file so removing the first source reveals the next one in
//! directory order. A transaction publishes updates atomically; a read transaction
//! holds one consistent snapshot throughout the caller's run.

use std::fs::{self, File, OpenOptions};
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::time::Duration;

use jpp_effects::ReuseRule;
use jpp_effects::views::{CacheLookup, CachedReading};
use jpp_ir::key::CacheKey;
use jpp_ledger::Entry;
use rusqlite::{Connection, OptionalExtension, params};
use sha2::{Digest, Sha256};

use super::cache_index::{CacheIndexCounts, candidate};
use super::migrations::ledger_v2;

#[derive(Clone, Copy, Debug, Default)]
pub struct CacheDirectoryStats {
    pub ledgers: usize,
    pub skipped: usize,
    pub indexed: usize,
    pub counts: CacheIndexCounts,
}

pub struct DiskCacheIndex {
    db: Connection,
}

fn err(path: &Path, e: impl std::fmt::Display) -> String {
    format!("E-cache: --cache {}: {e}", path.display())
}

fn policy_hash() -> Vec<u8> {
    // Source changes to decoding, keying or admission invalidate derived data even
    // when the package version and ledger bytes stay the same.
    let mut h = Sha256::new();
    for source in [
        include_str!("disk_cache.rs"),
        include_str!("cache_index.rs"),
        include_str!("migrations.rs"),
        include_str!("../../../jpp-ledger/src/lib.rs"),
        include_str!("../../../jpp-ir/src/key.rs"),
        include_str!("../../../jpp-effects/src/kinds/mod.rs"),
        include_str!("../../../jpp-effects/src/kinds/ask.rs"),
        include_str!("../../../jpp-effects/src/kinds/do.rs"),
        include_str!("../../../jpp-effects/src/kinds/gen.rs"),
        include_str!("../../../jpp-effects/src/kinds/judge.rs"),
        include_str!("../../../jpp-effects/src/kinds/transform.rs"),
        include_str!("../../../jpp-effects/src/transform_table.rs"),
        include_str!("../../../jpp-lib/src/lib.rs"),
        include_str!("../../../jpp-lib/src/marks.rs"),
        include_str!("../../../../Cargo.lock"),
    ] {
        h.update((source.len() as u64).to_le_bytes());
        h.update(source.as_bytes());
    }
    h.finalize().to_vec()
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// Check the destination before creating it, including when a parent is a symlink.
fn private_root(root: &Path, source: &Path) -> Result<PathBuf, String> {
    let mut existing = root;
    while !existing.exists() {
        existing = existing
            .parent()
            .ok_or_else(|| err(root, "索引目录没有可用的父目录"))?;
    }
    let parent = fs::canonicalize(existing).map_err(|e| err(existing, e))?;
    let target = parent.join(root.strip_prefix(existing).map_err(|e| err(root, e))?);
    if target.starts_with(source) {
        return Err(err(root, "索引目录必须位于 --cache 目录之外"));
    }
    fs::create_dir_all(root).map_err(|e| err(root, e))?;
    let target = fs::canonicalize(root).map_err(|e| err(root, e))?;
    if target.starts_with(source) {
        return Err(err(root, "索引目录必须位于 --cache 目录之外"));
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&target, fs::Permissions::from_mode(0o700))
            .map_err(|e| err(&target, e))?;
    }
    Ok(target)
}

impl DiskCacheIndex {
    /// Open the index under the current user's private cache, outside the ledger directory.
    pub fn open(dir: &Path) -> Result<(Self, CacheDirectoryStats), String> {
        let base = std::env::var_os("XDG_CACHE_HOME")
            .filter(|p| !p.is_empty() && Path::new(p).is_absolute())
            .map(PathBuf::from)
            .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".cache")))
            .ok_or_else(|| err(dir, "没有 XDG_CACHE_HOME 或 HOME，无法建立私有索引"))?;
        let root = base.join("jpp/ledger-index");
        Self::open_at(dir, &root)
    }

    fn open_at(dir: &Path, root: &Path) -> Result<(Self, CacheDirectoryStats), String> {
        let source = fs::canonicalize(dir).map_err(|e| err(dir, e))?;
        let root = private_root(root, &source)?;
        let name = hex(&Sha256::digest(source.as_os_str().as_encoded_bytes()));
        let path = root.join(format!("{name}.sqlite3"));
        let f = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(false)
            .open(&path)
            .map_err(|e| err(&path, e))?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            f.set_permissions(fs::Permissions::from_mode(0o600))
                .map_err(|e| err(&path, e))?;
        }
        drop(f);
        let db = Connection::open(&path).map_err(|e| err(&path, e))?;
        db.busy_timeout(Duration::from_secs(300))
            .map_err(|e| err(&path, e))?;
        db.execute_batch(
            "PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON; PRAGMA temp_store=FILE;
             PRAGMA cache_size=-8192; PRAGMA mmap_size=0;
             CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value BLOB NOT NULL);
             CREATE TABLE IF NOT EXISTS files (
                 id INTEGER PRIMARY KEY, name BLOB UNIQUE NOT NULL, digest BLOB NOT NULL,
                 ordinal INTEGER NOT NULL, seen INTEGER NOT NULL, valid INTEGER NOT NULL);
             CREATE TABLE IF NOT EXISTS candidates (
                 file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
                 namespace INTEGER NOT NULL, digest TEXT NOT NULL, class INTEGER NOT NULL,
                 record TEXT NOT NULL, source TEXT NOT NULL,
                 PRIMARY KEY(file_id, namespace, digest)) WITHOUT ROWID;
             CREATE INDEX IF NOT EXISTS candidate_lookup ON candidates(namespace, digest, file_id);
             CREATE TABLE IF NOT EXISTS winners (
                 namespace INTEGER NOT NULL, digest TEXT NOT NULL, file_id INTEGER NOT NULL,
                 PRIMARY KEY(namespace, digest)) WITHOUT ROWID;
             CREATE TEMP TABLE dirty (namespace INTEGER NOT NULL, digest TEXT NOT NULL,
                 PRIMARY KEY(namespace, digest)) WITHOUT ROWID;",
        )
        .map_err(|e| err(&path, e))?;
        db.execute_batch("BEGIN IMMEDIATE")
            .map_err(|e| err(&path, e))?;
        // Scan after acquiring the writer lock: a waiting process must not publish
        // a directory listing captured before another process finished refreshing.
        let result = (|| {
            let mut files = Vec::new();
            for item in fs::read_dir(dir).map_err(|e| err(dir, e))? {
                let p = item.map_err(|e| err(dir, e))?.path();
                if p.is_file() {
                    files.push(p);
                }
            }
            files.sort();
            Self::refresh(&db, &files, &path)
        })();
        if let Err(e) = result {
            let _ = db.execute_batch("ROLLBACK");
            return Err(e);
        }
        let mut stats = result.unwrap();
        db.execute_batch("COMMIT; BEGIN")
            .map_err(|e| err(&path, e))?;
        // Establish the WAL snapshot before returning. It remains fixed while the
        // running program uses this index, even if another process refreshes it.
        // A different binary may have replaced the policy between COMMIT and BEGIN;
        // fail explicitly rather than treating its incompatible keys as misses.
        let snapshot_policy: Vec<u8> = db
            .query_row("SELECT value FROM meta WHERE key='policy'", [], |r| {
                r.get(0)
            })
            .map_err(|e| err(&path, e))?;
        if snapshot_policy != policy_hash() {
            return Err(err(&path, "索引在切换快照时被另一版本更新，请重试"));
        }
        let (ledgers, skipped): (usize, usize) = db
            .query_row(
                "SELECT COALESCE(SUM(valid), 0), COALESCE(SUM(1 - valid), 0) FROM files",
                [],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .map_err(|e| err(&path, e))?;
        stats.ledgers = ledgers;
        stats.skipped = skipped;
        let mut stmt = db.prepare(
            "SELECT c.class, COUNT(*) FROM winners w JOIN candidates c
             ON c.file_id=w.file_id AND c.namespace=w.namespace AND c.digest=w.digest GROUP BY c.class"
        ).map_err(|e| err(&path, e))?;
        let rows = stmt
            .query_map([], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, usize>(1)?)))
            .map_err(|e| err(&path, e))?;
        for row in rows {
            match row.map_err(|e| err(&path, e))? {
                (0, n) => stats.counts.judge = n,
                (1, n) => stats.counts.gen_ = n,
                (2, n) => stats.counts.transform = n,
                _ => return Err(err(&path, "索引类别无效")),
            }
        }
        drop(stmt);
        Ok((Self { db }, stats))
    }

    fn refresh(
        db: &Connection,
        files: &[PathBuf],
        db_path: &Path,
    ) -> Result<CacheDirectoryStats, String> {
        let sql = |e| err(db_path, e);
        let policy = policy_hash();
        let old: Option<Vec<u8>> = db
            .query_row("SELECT value FROM meta WHERE key='policy'", [], |r| {
                r.get(0)
            })
            .optional()
            .map_err(sql)?;
        if old.as_deref() != Some(policy.as_slice()) {
            db.execute_batch("DELETE FROM winners; DELETE FROM candidates; DELETE FROM files;")
                .map_err(sql)?;
            db.execute(
                "INSERT OR REPLACE INTO meta(key,value) VALUES('policy',?1)",
                [&policy],
            )
            .map_err(sql)?;
        }
        db.execute_batch("UPDATE files SET seen=0").map_err(sql)?;
        let transforms = jpp_lib::standard_transforms(None);
        let mut stats = CacheDirectoryStats::default();
        for (ordinal, file) in files.iter().enumerate() {
            let name = file.file_name().unwrap_or_default();
            let mut input = File::open(file).map_err(|e| err(file, e))?;
            let mut hasher = Sha256::new();
            let mut buf = [0u8; 65536];
            loop {
                let n = input.read(&mut buf).map_err(|e| err(file, e))?;
                if n == 0 {
                    break;
                }
                hasher.update(&buf[..n]);
            }
            let digest = hasher.finalize().to_vec();
            let existing: Option<(i64, Vec<u8>)> = db
                .query_row(
                    "SELECT id,digest FROM files WHERE name=?1",
                    [name.as_encoded_bytes()],
                    |r| Ok((r.get(0)?, r.get(1)?)),
                )
                .optional()
                .map_err(sql)?;
            let id = if let Some((id, old_digest)) = existing {
                db.execute(
                    "UPDATE files SET ordinal=?1,seen=1 WHERE id=?2",
                    params![ordinal, id],
                )
                .map_err(sql)?;
                if old_digest == digest {
                    continue;
                }
                db.execute("INSERT OR IGNORE INTO dirty SELECT namespace,digest FROM candidates WHERE file_id=?1", [id]).map_err(sql)?;
                db.execute("DELETE FROM candidates WHERE file_id=?1", [id])
                    .map_err(sql)?;
                db.execute(
                    "UPDATE files SET digest=?1,valid=0 WHERE id=?2",
                    params![digest, id],
                )
                .map_err(sql)?;
                id
            } else {
                db.execute(
                    "INSERT INTO files(name,digest,ordinal,seen,valid) VALUES(?1,?2,?3,1,0)",
                    params![name.as_encoded_bytes(), digest, ordinal],
                )
                .map_err(sql)?;
                db.last_insert_rowid()
            };
            stats.indexed += 1;
            input.seek(SeekFrom::Start(0)).map_err(|e| err(file, e))?;
            let mut bytes = Vec::new();
            input.read_to_end(&mut bytes).map_err(|e| err(file, e))?;
            if Sha256::digest(&bytes).as_slice() != digest.as_slice() {
                return Err(err(file, "读取时内容发生变化，请重试"));
            }
            let text = match String::from_utf8(bytes) {
                Ok(s) => s,
                Err(_) => continue,
            };
            let ledger = match ledger_v2::read_any(&text) {
                Ok((l, _, _)) => l,
                Err(_) => continue,
            };
            let gen_model = ledger
                .header
                .as_ref()
                .map(|h| h.gen_model_or_default())
                .unwrap_or("");
            let source_name = name.to_string_lossy();
            let mut insert = db.prepare_cached(
                "INSERT OR IGNORE INTO candidates(file_id,namespace,digest,class,record,source) VALUES(?1,?2,?3,?4,?5,?6)"
            ).map_err(sql)?;
            for (i, entry) in ledger.entries.iter().enumerate() {
                if let Some((judge, key, reading)) =
                    candidate(entry, &source_name, i + 1, gen_model, &transforms)
                {
                    let class = match entry {
                        Entry::Judge { .. } => 0,
                        Entry::Effect { kind, .. }
                            if matches!(
                                jpp_effects::by_name(kind).map(|s| s.reuse),
                                Some(ReuseRule::Generator)
                            ) =>
                        {
                            1
                        }
                        _ => 2,
                    };
                    let record =
                        serde_json::to_string(&reading.record).map_err(|e| err(file, e))?;
                    insert
                        .execute(params![
                            id,
                            if judge { 0 } else { 1 },
                            key,
                            class,
                            record,
                            reading.source
                        ])
                        .map_err(sql)?;
                }
            }
            db.execute("INSERT OR IGNORE INTO dirty SELECT namespace,digest FROM candidates WHERE file_id=?1", [id]).map_err(sql)?;
            db.execute("UPDATE files SET valid=1 WHERE id=?1", [id])
                .map_err(sql)?;
        }
        db.execute_batch(
            "INSERT OR IGNORE INTO dirty SELECT c.namespace,c.digest FROM candidates c JOIN files f ON f.id=c.file_id WHERE f.seen=0;
             DELETE FROM files WHERE seen=0;
             DELETE FROM winners WHERE (namespace,digest) IN (SELECT namespace,digest FROM dirty);
             INSERT INTO winners(namespace,digest,file_id)
             SELECT d.namespace,d.digest,
               (SELECT c.file_id FROM candidates c JOIN files f ON f.id=c.file_id
                WHERE c.namespace=d.namespace AND c.digest=d.digest ORDER BY f.ordinal LIMIT 1)
             FROM dirty d WHERE EXISTS
               (SELECT 1 FROM candidates c WHERE c.namespace=d.namespace AND c.digest=d.digest);"
        ).map_err(sql)?;
        Ok(stats)
    }

    fn lookup(&self, namespace: i64, digest: &str) -> Option<CachedReading> {
        let result: Result<Option<(String, String)>, _> = self
            .db
            .query_row(
                "SELECT c.record,c.source FROM winners w JOIN candidates c
             ON c.file_id=w.file_id AND c.namespace=w.namespace AND c.digest=w.digest
             WHERE w.namespace=?1 AND w.digest=?2",
                params![namespace, digest],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional();
        // CacheLookup predates fallible lookups. Do not silently turn an I/O or
        // corruption error into a cache miss and an unintended backend call.
        result
            .expect("E-cache: 无法读取 SQLite 缓存索引")
            .map(|(record, source)| CachedReading {
                record: serde_json::from_str(&record).expect("E-cache: SQLite 缓存条目损坏"),
                source,
            })
    }
}

impl CacheLookup for DiskCacheIndex {
    fn get(&self, key: &CacheKey) -> Option<CachedReading> {
        self.lookup(0, &key.digest())
    }
    fn get_effect(&self, digest: &str) -> Option<CachedReading> {
        self.lookup(1, digest)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::store::CacheIndex;
    use crate::value::Answer;
    use jpp_ledger::{EffectKey, Header, JudgeKey, Ledger};
    use serde_json::json;
    use std::sync::atomic::{AtomicUsize, Ordering};

    static NEXT: AtomicUsize = AtomicUsize::new(0);
    struct Fixture {
        root: PathBuf,
        sources: PathBuf,
        index: PathBuf,
    }
    impl Fixture {
        fn new() -> Self {
            let root = std::env::temp_dir().join(format!(
                "jpp-disk-cache-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            fs::create_dir(&root).unwrap();
            let sources = root.join("sources");
            fs::create_dir(&sources).unwrap();
            let index = root.join("private");
            Self {
                root,
                sources,
                index,
            }
        }
        fn write(&self, name: &str, text: &str) {
            fs::write(self.sources.join(name), text).unwrap();
        }
        fn open(&self) -> (DiskCacheIndex, CacheDirectoryStats) {
            DiskCacheIndex::open_at(&self.sources, &self.index).unwrap()
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.root).unwrap();
        }
    }

    fn judge_key() -> CacheKey {
        JudgeKey::new("m", "s", "q", "noul", 0, 0, 99).cache_key()
    }
    fn ledger(p: f64) -> Ledger {
        let mut l = Ledger::new();
        l.set_header(Header::new(1, 1.0, "m", "r1", "h").with_gen(Some("generator".into()), None));
        let mut judge = Entry::judge("k", Answer::Noul(p), 0, 0.0, "m", 1);
        if let Entry::Judge { jkey, .. } = &mut judge {
            *jkey = Some(JudgeKey::new("m", "s", "q", "noul", 0, 0, 1));
        }
        let mut reused = judge.clone();
        if let Entry::Judge {
            key, reused_from, ..
        } = &mut reused
        {
            *key = "earlier-reused".into();
            *reused_from = Some("old".into());
        }
        l.put(reused);
        l.put(judge);
        l.put(Entry::effect(
            EffectKey::new("gen", &["1", "prompt", "", "1", "0"]),
            "gen",
            json!({"__fail":"timeout"}),
            0.0,
        ));
        l.put(Entry::effect(
            EffectKey::new("gen", &["2", "prompt", "", "1", "0"]),
            "gen",
            json!(["ok"]),
            0.0,
        ));
        l.put(Entry::effect(
            EffectKey::new("transform", &["3", "host:mat_marks@1", "", "input"]),
            "transform",
            json!(["external"]),
            0.0,
        ));
        l.put(Entry::effect(
            EffectKey::new("transform", &["4", "host:diagnose@1", "", "input"]),
            "transform",
            json!(["local"]),
            0.0,
        ));
        l
    }
    fn gen_key() -> String {
        EffectKey::new("gen", &["9", "prompt", "", "1", "0"])
            .cache_digest(Some("generator"))
            .unwrap()
    }
    fn transform_key(name: &str) -> String {
        EffectKey::new("transform", &["9", name, "", "input"])
            .cache_digest(None)
            .unwrap()
    }

    // Construct a valid v2 chain from a synthetic v5 ledger. The existing migration
    // remains the oracle for admission and conversion.
    fn as_v2(l: &Ledger) -> String {
        let encoded = l.encode();
        let mut lines = encoded.lines();
        let mut head: serde_json::Value = serde_json::from_str(lines.next().unwrap()).unwrap();
        head["version"] = json!(2);
        let head = serde_json::to_string(&head).unwrap();
        let mut prev = jpp_value::value::hash_of(&["ledger-line", &head]);
        let mut out = format!("{head}\n");
        for line in lines {
            let mut row: serde_json::Value = serde_json::from_str(line).unwrap();
            row["prev"] = json!(prev);
            let line = serde_json::to_string(&row).unwrap();
            prev = jpp_value::value::hash_of(&["ledger-line", &line]);
            out.push_str(&line);
            out.push('\n');
        }
        out
    }

    #[test]
    fn matches_memory_index_and_reuses_unchanged_sources() {
        let f = Fixture::new();
        let a = ledger(0.8);
        let b = ledger(0.2);
        f.write("b.jsonl", &b.encode());
        f.write("a.jsonl", &a.encode());
        f.write("v2.jsonl", &as_v2(&b));
        f.write("broken.txt", "not a ledger\n");
        fs::write(f.sources.join("binary"), [0xff]).unwrap();
        let mut truncated = ledger(0.4).encode();
        truncated.push_str("{unfinished");
        f.write("truncated.jsonl", &truncated);
        fs::create_dir(f.sources.join("ignored-directory")).unwrap();
        let v2 = ledger_v2::read_any(&as_v2(&b)).unwrap().0;
        let expected = CacheIndex::build(&[
            ("a.jsonl".into(), a),
            ("b.jsonl".into(), b),
            (
                "truncated.jsonl".into(),
                ledger_v2::read_any(&truncated).unwrap().0,
            ),
            ("v2.jsonl".into(), v2),
        ]);
        let (disk, stats) = f.open();
        assert_eq!((stats.ledgers, stats.skipped, stats.indexed), (4, 2, 6));
        assert_eq!(stats.counts, expected.counts());
        assert_eq!(disk.get(&judge_key()), expected.get(&judge_key()));
        assert_eq!(disk.get_effect(&gen_key()), expected.get_effect(&gen_key()));
        assert_eq!(
            disk.get_effect(&transform_key("host:diagnose@1")),
            expected.get_effect(&transform_key("host:diagnose@1"))
        );
        assert!(
            disk.get_effect(&transform_key("host:mat_marks@1"))
                .is_none()
        );
        assert_eq!(disk.get(&judge_key()).unwrap().source, "a.jsonl#2");
        drop(disk);
        let (_, warm) = f.open();
        assert_eq!(warm.indexed, 0);
        assert_eq!(warm.counts, expected.counts());
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(
                fs::metadata(&f.index).unwrap().permissions().mode() & 0o777,
                0o700
            );
            let database = fs::read_dir(&f.index)
                .unwrap()
                .map(|x| x.unwrap().path())
                .find(|p| p.extension().is_some_and(|e| e == "sqlite3"))
                .unwrap();
            assert_eq!(
                fs::metadata(database).unwrap().permissions().mode() & 0o777,
                0o600
            );
        }
    }

    #[test]
    fn content_changes_deletion_and_snapshots_keep_first_source() {
        let f = Fixture::new();
        f.write("a", &ledger(0.8).encode());
        f.write("b", &ledger(0.2).encode());
        let (old, _) = f.open();
        let old_hit = old.get(&judge_key()).unwrap();
        assert_eq!(old_hit.source, "a#2");
        let p = f.sources.join("a");
        let before = fs::metadata(&p).unwrap();
        let changed = ledger(0.4).encode();
        assert_eq!(before.len(), changed.len() as u64);
        fs::write(&p, changed).unwrap();
        File::options()
            .write(true)
            .open(&p)
            .unwrap()
            .set_times(std::fs::FileTimes::new().set_modified(before.modified().unwrap()))
            .unwrap();
        let (new, stats) = f.open();
        assert_eq!(
            stats.indexed, 1,
            "same size and mtime must not hide changed content"
        );
        assert_ne!(new.get(&judge_key()), Some(old_hit.clone()));
        assert_eq!(
            old.get(&judge_key()),
            Some(old_hit),
            "open readers keep their original SQLite snapshot"
        );
        drop(new);
        drop(old);
        fs::remove_file(p).unwrap();
        let (after_delete, stats) = f.open();
        assert_eq!(stats.indexed, 0);
        assert_eq!(after_delete.get(&judge_key()).unwrap().source, "b#2");
        drop(after_delete);
        f.write("0-first", &ledger(0.6).encode());
        let (after_insert, _) = f.open();
        assert_eq!(after_insert.get(&judge_key()).unwrap().source, "0-first#2");
    }

    #[test]
    fn rejects_index_inside_source_and_preserves_incremental_memory_admission() {
        let f = Fixture::new();
        let inside = f.sources.join("index");
        assert!(
            DiskCacheIndex::open_at(&f.sources, &inside)
                .err()
                .unwrap()
                .contains("E-cache")
        );
        assert!(!inside.exists());
        let a = ledger(0.8);
        let b = ledger(0.2);
        let expected = CacheIndex::build(&[("a".into(), a.clone()), ("b".into(), b.clone())]);
        let mut actual = CacheIndex::default();
        let transforms = jpp_lib::standard_transforms(None);
        actual.extend_ledger("a", &a, &transforms);
        actual.extend_ledger("b", &b, &transforms);
        assert_eq!(actual.counts(), expected.counts());
        assert_eq!(actual.get(&judge_key()), expected.get(&judge_key()));
        assert_eq!(
            actual.get_effect(&gen_key()),
            expected.get_effect(&gen_key())
        );
        assert!(
            actual
                .get_effect(&transform_key("host:mat_marks@1"))
                .is_none()
        );
    }
}
