//! JARVIS Rust Core: the Oracle's change-sweep file hasher.

pub mod oracle_scan;

#[pyo3::pymodule]
fn jarvis_rust_core(_py: pyo3::Python<'_>, m: &pyo3::types::PyModule) -> pyo3::PyResult<()> {
    oracle_scan::register(m)
}
