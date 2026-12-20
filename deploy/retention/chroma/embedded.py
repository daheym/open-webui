"""Restrict the pinned Chroma 1.5.9 source to its in-process storage API."""

from pathlib import Path


def replace(path, old, new=''):
    source = path.read_text()
    if source.count(old) != 1:
        raise ValueError(f'Review Chroma source changes in {path}')
    path.write_text(source.replace(old, new))


def section(path, start, end, new=''):
    source = path.read_text()
    begin = source.index(start)
    replace(path, source[begin : source.index(end, begin)], new)


# Archive extraction times otherwise change the embedded SQL migrations'
# metadata and binary digest even when all migration bytes are identical.
replace(
    Path('Cargo.toml'),
    '"include-exclude", "debug-embed"',
    '"include-exclude", "debug-embed", "deterministic-timestamps"',
)

# Only the local executor and its storage dependencies. Omit the server,
# Swagger UI, CLI and the archive extraction dependencies they bring along.
frontend = Path('rust/frontend')
replace(frontend / 'Cargo.toml', 'utoipa-swagger-ui = { version = "9", features = ["axum"] }')
(frontend / 'src/lib.rs').write_text("""
pub mod config;
pub mod executor;
pub mod get_collection_with_segments_provider;
pub mod impls;
mod types;
use get_collection_with_segments_provider::*;
pub use config::FrontendConfig;
pub use impls::Frontend;
""")

bindings = Path('rust/python_bindings')
replace(bindings / 'Cargo.toml', 'chroma-cli = { workspace = true }')
module = bindings / 'src/lib.rs'
replace(module, 'use crate::bindings::cli;')
replace(
    module,
    'm.add_function(wrap_pyfunction!(cli, m)?)?;',
    'm.add("NotFoundError", m.py().get_type::<errors::NotFoundError>())?;',
)
# The Python SDK defines error classes on import. Use native exceptions
# instead, so no server, SDK or model-loading code needs to be installed.
section(
    bindings / 'src/errors.rs',
    'pyo3::import_exception!',
    '#[derive(Error, Debug)]',
    """
use pyo3::exceptions::{PyPermissionError as ChromaAuthError, PyPermissionError as AuthorizationError,
    PyValueError as InvalidArgumentError, PyRuntimeError as InternalError};
pyo3::create_exception!(chromadb_rust_bindings, NotFoundError, pyo3::exceptions::PyException);

""",
)
api = bindings / 'src/bindings.rs'
replace(api, 'use chroma_cli::chroma_cli;')
replace(api, 'pyclass, pyfunction, pymethods, types::PyAnyMethods, Python', 'pyclass, pymethods, Python')
section(api, '#[pyfunction]', '//////////////////////// PyMethods')
section(api, '    fn get_version(', '\n}')

# CVE-2026-45829. WebUI supplies the vectors. Do not accept an embedding
# function, schema or arbitrary model configuration at collection creation.
replace(api, 'configuration_json_str = None, schema_str = None, ')
section(api, '        configuration_json_str: Option<String>,', '        metadata: Option<Metadata>,')
section(
    api,
    '        let configuration_json = match configuration_json_str',
    '        let database_name =',
    """
        let configuration = Some(InternalCollectionConfiguration::try_from_config(
            CollectionConfiguration { hnsw: None, spann: None, embedding_function: None },
            self.frontend.get_default_knn_index(),
            metadata.clone(),
        )?);
        let schema = None;

""",
)

# CVE-2026-45833. Never let a record update replace a collection's model
# settings. WebUI looks up collections by scoped name and only writes records.
section(
    api,
    '    #[pyo3(signature = (collection_id, tenant = DEFAULT_TENANT.to_string()',
    '    fn delete_collection(',
)
replace(api, 'CollectionMetadataUpdate, ')
replace(api, ', GetCollectionByIdRequest')
replace(api, 'InternalUpdateCollectionConfiguration, ')
replace(api, ' UpdateCollectionConfiguration, UpdateCollectionRequest,')
replace(api, ', WrappedSerdeJsonError')
replace(bindings / 'Cargo.toml', 'serde_json = { workspace = true }')
