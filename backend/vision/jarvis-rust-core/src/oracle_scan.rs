//! Read and hash Python sources for the Oracle's change sweep.
//!
//! The sweep compares each file against the digest stored when it was indexed,
//! so a digest here must equal Python's
//! `hashlib.md5(path.read_text(encoding="utf-8").encode()).hexdigest()`. That
//! means strict UTF-8 and universal newlines: md5 of the raw bytes would mark
//! every CRLF file as changed on every sweep.

use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::{Path, PathBuf};

use md5::{Digest, Md5};
use once_cell::sync::Lazy;
use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use rayon::prelude::*;

// Half the cores, because a sweep shouldn't compete with the work it serves.
static POOL: Lazy<rayon::ThreadPool> = Lazy::new(|| {
    rayon::ThreadPoolBuilder::new()
        .num_threads((num_cpus::get() / 2).max(1))
        .thread_name(|i| format!("oracle-scan-{i}"))
        .build()
        .expect("oracle scan thread pool")
});

fn hex(digest: &[u8]) -> String {
    digest.iter().map(|b| format!("{b:02x}")).collect()
}

/// Digest of decoded source, or `None` if `bytes` isn't valid UTF-8.
pub fn digest_source(bytes: &[u8]) -> Option<String> {
    std::str::from_utf8(bytes).ok()?;
    if !bytes.contains(&b'\r') {
        return Some(hex(&Md5::digest(bytes)));
    }
    let mut hasher = Md5::new();
    let mut rest = bytes;
    while let Some(i) = rest.iter().position(|&b| b == b'\r') {
        hasher.update(&rest[..i]);
        hasher.update(b"\n");
        let skip = if rest.get(i + 1) == Some(&b'\n') { 2 } else { 1 };
        rest = &rest[i + skip..];
    }
    hasher.update(rest);
    Some(hex(&hasher.finalize()))
}

fn digest_file(path: &Path) -> Option<String> {
    digest_source(&std::fs::read(path).ok()?)
}

/// One digest per path, in order. `None` means the file couldn't be read or
/// decoded, and the caller retries it in Python to report why.
#[pyfunction]
fn hash_source_files(py: Python<'_>, paths: Vec<PathBuf>) -> PyResult<Vec<Option<String>>> {
    py.allow_threads(|| {
        catch_unwind(AssertUnwindSafe(|| {
            POOL.install(|| paths.par_iter().map(|p| digest_file(p)).collect())
        }))
    })
    .map_err(|_| PyRuntimeError::new_err("oracle scan worker panicked"))
}

pub fn register(m: &PyModule) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(hash_source_files, m)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matches_python_digests() {
        // Expected values come from hashlib.md5 on the newline-translated text.
        assert_eq!(digest_source(b"").unwrap(), "d41d8cd98f00b204e9800998ecf8427e");
        assert_eq!(digest_source(b"a\n").unwrap(), "60b725f10c9c85c70d97880dfe8191b3");
    }

    #[test]
    fn translates_every_newline_form() {
        let lf = digest_source(b"a\nb\nc\n\n").unwrap();
        assert_eq!(digest_source(b"a\r\nb\rc\r\n\r").unwrap(), lf);
    }

    #[test]
    fn rejects_invalid_utf8() {
        assert_eq!(digest_source(b"\xff\xfe"), None);
        assert_eq!(digest_source(b"\xed\xa0\x80"), None); // a surrogate
    }

    #[test]
    fn keeps_a_bom_because_python_does() {
        assert_ne!(digest_source(b"\xef\xbb\xbfa").unwrap(), digest_source(b"a").unwrap());
    }

    #[test]
    fn missing_file_is_none() {
        assert_eq!(digest_file(Path::new("/nonexistent/oracle-scan")), None);
    }
}
