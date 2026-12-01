# gh-18208: Uploads fail in an iframe sandboxed without allow-same-origin

## Summary

When an app runs in an iframe sandboxed without `allow-same-origin` (an opaque
origin), `st.file_uploader` uploads never reach the server. The bundled axios
reads `document.cookie` without a guard, and that read throws a `SecurityError`
before the request is sent. #17409 fixed the same problem in Streamlit's own
`getCookie`/`setCookie`, so the app now loads in this setup, but uploads still
fail.

## Finding

**Bug confirmed on 1.67.0.** The cause is unchanged on `develop` (`04884fb17d`):
`csrfRequest` and the axios version (1.21.1) are the same.

## Reproduction

The repro used the released 1.67.0 wheel in a throwaway venv, run with
`--server.enableXsrfProtection false --server.enableCORS false` on port 8600.

`verify_gh_18208.py` uses Playwright route interception to serve
`http://localhost:8600/__host.html`, a host page on the same origin that frames
`/?embed=true` in a sandboxed iframe. It also adds `Access-Control-Allow-Origin: *`
to `/static/**`, then uploads `hello.txt` (5 bytes).

| Sandbox flags | `self.origin` in frame | `PUT /_stcore/upload_file` | App output |
|---|---|---|---|
| `allow-scripts allow-forms allow-popups allow-modals allow-downloads` | `'null'` | none sent | `upload=none` (script exit 1) |
| same flags plus `allow-same-origin` | `'http://localhost:8600'` | `[204]` | `upload=hello.txt:5` (script exit 0) |

The console output on the bug path matches the report:

```
Client Error: File uploader error on file upload - SecurityError: Failed to read the 'cookie' property from 'Document': The document is sandboxed and lacks the 'allow-same-origin' flag.
```

Screenshots: `repro_gh_18208_bug.png`, `repro_gh_18208_workaround.png`.

## Root Cause

`DefaultStreamlitEndpoints.csrfRequest`
(`frontend/connection/src/DefaultStreamlitEndpoints.ts:383`) sends uploads and
deletes through `axios.request(params)`. It sets `X-Xsrftoken` itself from
`getCookie("_streamlit_xsrf")` when XSRF is on, but it does not turn off axios's
own XSRF handling.

The axios request-config resolver in the 1.67.0 bundle (`static/js/axios.*.js`)
runs this check:

```js
if (K.hasStandardBrowserEnv && (B.isFunction(a) && (a = a(n)), a === !0 || a == null && cn(n.url))) {
  let e = o && s && t(s); ...   // t = cookies.read -> document.cookie
}
```

Here `a` is `withXSRFToken`. `cn` is `isURLSameOrigin`, which compares against
`location`. In the opaque frame, `location` still has the server's scheme, host,
and port, so every upload URL counts as same-origin. The code then calls
`read(xsrfCookieName)`, which does `let t = document.cookie` with no try/catch,
and that read throws.

**Fix direction:** pass `withXSRFToken: false` in the config `csrfRequest`
builds. With `a === false`, the check above short-circuits and axios never
touches cookies. Streamlit's own `X-Xsrftoken` header stays the only source of
the token. The fix is a one-line change plus a unit test in
`DefaultStreamlitEndpoints.test.ts`. If Streamlit ever relied on axios's default
`XSRF-TOKEN` cookie handling, this change would affect that, but Streamlit uses
`_streamlit_xsrf` and sets the header itself, so it doesn't.

## Workaround

The workaround is on the host side: add `allow-same-origin` to the iframe's
`sandbox`. I verified it on 1.67.0 with
`WITH_SAME_ORIGIN=1 verify_gh_18208.py`, which got `PUT 204` and exit 0. It gives
up opaque-origin isolation, so hosts that need that have no workaround. The
workaround can't run as widgets in `app.py` because the sandbox is set by the
embedding page, so `app.py` documents it with code snippets instead.

## Classification

- **Type:** Bug
- **Status:** Confirmed on 1.67.0; same code on `develop`
- **Areas:** frontend, `connection/DefaultStreamlitEndpoints` (file upload/delete
  via axios)
- **Priority:** P3. This blocks uploads only in a specific situation: a host-
  controlled sandbox without `allow-same-origin`, plus XSRF and CORS disabled,
  plus CORS headers on static assets. It isn't a regression, and a host-side
  workaround exists.
- **Fix complexity:** Small. Add `withXSRFToken: false` to the `csrfRequest` axios
  config and add a unit test.
