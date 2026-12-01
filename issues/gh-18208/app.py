"""
Reproduction for GitHub Issue #18208
Title: Uploads fail in an iframe sandboxed without allow-same-origin: the bundled
       axios reads document.cookie unguarded
URL: https://github.com/streamlit/streamlit/issues/18208

Expected: In an iframe sandboxed without allow-same-origin, picking a file sends
          PUT /_stcore/upload_file/... (204) and the app shows the file.
Actual:   No upload request is sent. The console logs
          "SecurityError: Failed to read the 'cookie' property from 'Document'".
Reported version: 1.67.0
"""

import streamlit as st

st.title("Issue #18208: Uploads fail in a sandboxed iframe without allow-same-origin")
st.info("🔗 [View original issue](https://github.com/streamlit/streamlit/issues/18208)")

# --- Issue Overview ---
st.header("Issue Overview")
st.write(
    "**Expected:** When the app is framed with "
    "`sandbox` but without `allow-same-origin` (an opaque origin), "
    "uploading a file succeeds and the app prints `upload=<name>:<size>`."
)
st.error(
    "**Actual (Bug):** No upload request goes out. The file uploader logs "
    "`SecurityError: Failed to read the 'cookie' property from 'Document': "
    "The document is sandboxed and lacks the 'allow-same-origin' flag.` "
    "The bundled axios reads `document.cookie` for its XSRF header without a "
    "try/catch, and the read throws at an opaque origin."
)

st.divider()

# --- Bug Demonstration ---
st.header("Bug Demonstration")
st.warning(
    "This bug only appears when the app is embedded in a sandboxed iframe that "
    "the host page controls, so it can't be triggered on this page directly. "
    "The uploader below works here because this page is not sandboxed."
)
st.write(
    """
**Steps (local):**
1. Run this app with `--server.enableXsrfProtection false --server.enableCORS false`.
2. Serve a host page on the same host and port that frames the app:
   """
)
st.code(
    """<iframe src="http://localhost:8501/?embed=true"
        sandbox="allow-scripts allow-forms allow-popups allow-modals allow-downloads">
</iframe>""",
    language="html",
)
st.write(
    """
3. Serve `/static/*` with `Access-Control-Allow-Origin: *`. The module scripts
   load in CORS mode from the opaque origin.
4. Pick any file in the uploader below and check the browser console.
"""
)

f = st.file_uploader("upload")
st.write(f"upload={f.name}:{f.size}" if f else "upload=none")

st.divider()

# --- Workaround ---
st.header("Workaround")
st.write(
    "The workaround is on the host page, so it can't be run as a widget here. "
    "Add `allow-same-origin` to the iframe's `sandbox` attribute. The frame then "
    "keeps the server's origin, `document.cookie` is readable, and the upload "
    "returns `PUT 204`. This drops the opaque-origin isolation, so it only suits "
    "hosts that can accept that."
)
st.code(
    """<iframe src="http://localhost:8501/?embed=true"
        sandbox="allow-scripts allow-forms allow-popups allow-modals allow-downloads allow-same-origin">
</iframe>""",
    language="html",
)
st.write(
    "If the host must keep the opaque origin, there is no workaround short of "
    "patching Streamlit's frontend."
)

st.divider()

# --- Environment ---
st.header("Environment")
st.code(f"Streamlit version: {st.__version__}")
