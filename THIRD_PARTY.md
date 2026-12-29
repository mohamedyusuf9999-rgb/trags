# Third-party components and licenses

T.R.A.G.S is released under the **Apache License 2.0** (`LICENSE`). This file records the third-party components the project uses (Phase 1–3, v0.3.0) and the optional local models/tools it integrates with but neither bundles nor downloads. License identifiers follow each project's own metadata; verify the bundled license text in a distribution before redistributing it.

## Runtime dependencies (Python, installed via `pyproject.toml`)

| Package | Version | License | Used for |
| --- | --- | --- | --- |
| FastAPI | 0.115.6 | MIT | Local HTTP API |
| Starlette | 0.41.3 | BSD-3-Clause | ASGI framework (FastAPI dependency) |
| Uvicorn | 0.30.6 | BSD-3-Clause | Local ASGI server |
| Pydantic | 2.10.4 | MIT | Request validation |
| pydantic_core | 2.27.2 | MIT | Pydantic core (dependency) |
| annotated-types | 0.7.0 | MIT | Pydantic dependency |
| typing_extensions | 4.13.2 | PSF-2.0 | Typing backports |
| anyio | 4.5.2 | MIT | Async compatibility |
| h11 | 0.16.0 | MIT | HTTP/1.1 protocol |
| httpcore | 1.0.9 | BSD-3-Clause | HTTP transport used by httpx |
| httpx | 0.27.2 | BSD-3-Clause | Loopback OpenAI-compatible client for local LLM proposals, status LED and chat (and tests) |
| sniffio | 1.3.1 | MIT OR Apache-2.0 | Async library detection |
| idna | 3.15 | BSD-3-Clause | Internationalized domain names |
| certifi | 2026.11.20 | MPL-2.0 | CA bundle for httpx (LLM calls are restricted to loopback hosts) |
| click | 8.1.8 | BSD-3-Clause | CLI support (Uvicorn dependency) |
| colorama | 0.4.6 | BSD-3-Clause | Windows console colours |
| python-multipart | 0.0.12 | Apache-2.0 | Multipart file uploads |
| SQLAlchemy | 2.0.36 | MIT | ORM and SQLite access (including vector storage) |
| greenlet | 3.1.1 | MIT | SQLAlchemy async/sync bridge |
| Alembic | 1.13.3 | MIT | Schema migrations |
| Mako | 1.3.12 | MIT | Alembic templating |
| MarkupSafe | 2.1.5 | BSD-3-Clause | Safe HTML templating |
| lxml | 5.3.0 | BSD-3-Clause | XML parsing and byte-accurate re-serialization |
| Jinja2 | 3.1.4 | BSD-3-Clause | HTML report rendering |
| openpyxl | 3.1.5 | MIT | XLSX report generation |
| et_xmlfile | 2.0.0 | MIT | openpyxl dependency |

## Development and test dependencies

| Package | Version | License |
| --- | --- | --- |
| pytest | 8.3.4 | MIT |
| exceptiongroup | 1.3.2 | MIT |
| iniconfig | 2.1.0 | MIT |
| pluggy | 1.5.0 | MIT |
| packaging | 26.2 | Apache-2.0 OR BSD-2-Clause |
| tomli | 2.5.0 | MIT |
| importlib_metadata | 8.5.0 | Apache-2.0 |
| importlib_resources | 6.4.5 | Apache-2.0 |
| zipp | 3.20.2 | MIT |
| pip, setuptools, wheel | 24.3.1 / 75.3.2 / 0.45.1 | MIT |

`httpx` (BSD-3-Clause) and `httpcore` (BSD-3-Clause) are runtime dependencies; tests use `httpx.MockTransport` and FastAPI's test client instead of any external network.

## Frontend dependencies (npm, `app/frontend/package.json`)

| Package | Version | License | Used for |
| --- | --- | --- | --- |
| React / React DOM | 18.3.1 | MIT | UI framework |
| ProseMirror (`prosemirror-model`, `-state`, `-view`, `-transform`, `-history`, `-keymap`) | 1.26.0 / 1.4.4 / 1.45.0 / 1.13.1 / 1.5.3 / 1.2.3 | MIT | RTL target editor with protected, movable inline-tag nodes |
| Vite | 6.4.6 | MIT | Build tool and local dev server |
| @vitejs/plugin-react | 4.7.0 | MIT | React support for Vite |
| TypeScript | 5.9.3 | Apache-2.0 | Type checking |
| @types/react / @types/react-dom | 18.3.33 / 18.3.7 | MIT | Type definitions |

Transitive npm packages installed by `npm ci` (for example esbuild, Rollup, Babel and PostCSS tooling) are MIT, BSD, ISC or Apache-2.0 licensed; consult `app/frontend/node_modules/*/LICENSE*` for their full texts. Packages that ship a separate native binary (e.g. esbuild, Rollup's optional platform binary) are covered by their respective MIT licenses.

## Original components included in T.R.A.G.S (Apache-2.0)

- Deterministic hashing embedding provider `trags-hash-v1` (256-d, feature hashing over lexical tokens/character n-grams; no third-party code, model weights or tokenizers).
- Deterministic QA engine, ICU MessageFormat parser, terminology matcher, retrieval scoring, prompt builder, marker parser, section splitter, XLIFF parser/patcher and report generators.
- The vector index lives in the existing SQLite database (`embedding_vectors` table); no native vector extension is required or installed.

## Optional local resources and external tools (not bundled, not downloaded by T.R.A.G.S, not required)

T.R.A.G.S never downloads models, tokenizers or weights. The components below are listed for transparency; in this checkout only the local LM Studio models and CLI binaries exist outside the repository, and BGE-M3 is absent. `sentence-transformers`, `sqlite-vec`, Okapi, CAMeL Tools and `sqlite-vec` are not installed in `.venv`.

| Component | Status in T.R.A.G.S | License status | Notes |
| --- | --- | --- | --- |
| Qwen3.5-9B-GGUF (`Qwen3.5-9B-Q4_K_M.gguf`) | Optional local generation model, used only through a user-started loopback server | Apache-2.0 (per upstream model card; confirm at distribution time) | Default model path `I:\.lmstudio\models\Qwen3.5-9B-GGUF\Qwen3.5-9B-Q4_K_M.gguf` is stored as configuration and shown in the UI; T.R.A.G.S sends the configured model identifier (default `qwen3.5-9b`) to `<base_url>/chat/completions`. Never bundled or downloaded. |
| BGE-M3 embedding model | Optional embedding backend (`embedding_provider=bge-m3` or `auto`) | MIT (per upstream model card; confirm at distribution time) | Used only when the local directory (default `I:\.lmstudio\models\BGE-M3`) exists and `sentence-transformers` is importable. Absent here; the deterministic `trags-hash-v1` provider is the active fallback. Setting `bge-m3` without it returns `422 embedding_unavailable`; never downloaded. |
| `sentence-transformers` (Python package) | Optional runtime for the BGE-M3 adapter | Apache-2.0 (per upstream project metadata; confirm before installing) | Not installed and not listed in `pyproject.toml`; `pip install` is the user's choice. Never installed automatically. |
| LM Studio | External desktop app / local OpenAI-compatible server | Proprietary freeware; separate LM Studio license terms | Not bundled or linked. Users run it themselves on loopback (default `http://127.0.0.1:1234/v1`). |
| Okapi Framework (Longhorn / Rainbow / Tikal), 1.48.0 | Optional external interop, unused | Apache-2.0 | No Okapi code is bundled, installed or invoked. |
| `sqlite-vec` | Not used | Pre-1.0; license to be confirmed before any adoption | Vectors are stored and scanned in ordinary SQLite tables; `sqlite-vec` is not installed. |
| CAMeL Tools | Not used | Mixed; **GPL-licensed data or components are excluded** | Only permissively licensed pieces could ever be considered; not installed. |
| TranslateGemma | Excluded | — | Not used or planned as a dependency. |

## Test fixtures

All files in `tests/` are invented synthetic fixtures authored for this project. The private client files under `fixtures/incoming/` are git-ignored, used for structural smoke checks only (counts/hashes, never text in assertions or logs) and never redistributed with the source or included in audit details.
