import { useEffect, useState } from "react";
import { api, REQUIRED_FEATURES, UI_VERSION } from "../api";

// DEV-11: after a deploy, users kept an old UI open (or the backend was still the old image).
// Compare this build with the backend's and say what to do.
export default function VersionBanner() {
  const [skew, setSkew] = useState(null);

  useEffect(() => {
    const check = () =>
      api
        .version()
        .then((v) => {
          const missing = REQUIRED_FEATURES.filter((f) => !(v.features || []).includes(f));
          if (missing.length) setSkew({ kind: "backend-old", v, missing });
          else if (UI_VERSION !== "dev" && v.git_sha !== "dev" && v.git_sha !== UI_VERSION)
            setSkew({ kind: "ui-old", v });
          else setSkew(null);
        })
        .catch((e) => {
          if (e.status === 404) setSkew({ kind: "backend-old", v: {}, missing: ["/api/version"] });
        });
    check();
    window.addEventListener("focus", check);
    return () => window.removeEventListener("focus", check);
  }, []);

  if (!skew) return null;
  return (
    <div className="health-banner warn" role="status" data-testid="version-banner">
      {skew.kind === "ui-old" ? (
        <>
          <strong>A new version of ReadMind was deployed</strong> (server {skew.v.git_sha}, this page {UI_VERSION}).
          <button type="button" className="chip" onClick={() => window.location.reload()}>
            Reload
          </button>
        </>
      ) : (
        <>
          <strong>The server is running an older version than this page.</strong> Some features may not work until
          the backend deploy finishes (missing: {skew.missing.join(", ")}).
        </>
      )}
    </div>
  );
}
