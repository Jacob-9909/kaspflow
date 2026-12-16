"""Publish the exported site to the Vercel project as a production deployment.

Uses the REST API instead of the Vercel CLI: a project-scoped token (vcp_...)
may deploy its project but cannot read the user, which the CLI requires.
Needs VERCEL_TOKEN and VERCEL_SCOPE (team slug). Standard library only.
"""

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

API = "https://api.vercel.com"
PROJECT = "kaspflow-paper"


def call(method, path, token, scope, body=None, headers=None):
    request = Request(
        f"{API}{path}{'&' if '?' in path else '?'}slug={scope}",
        data=body,
        method=method,
        headers={"Authorization": f"Bearer {token}", **(headers or {})},
    )
    try:
        with urlopen(request, timeout=60) as response:
            return json.load(response)
    except HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise SystemExit(f"Vercel {method} {path} 실패 · {exc.code} {detail}") from None


def publish(site, token, scope):
    files = []
    for path in sorted(p for p in Path(site).rglob("*") if p.is_file()):
        data = path.read_bytes()
        digest = hashlib.sha1(data).hexdigest()
        call("POST", "/v2/files", token, scope, data, {
            "Content-Type": "application/octet-stream",
            "x-vercel-digest": digest,
        })
        files.append({"file": path.relative_to(site).as_posix(), "sha": digest, "size": len(data)})
    body = json.dumps({
        "name": PROJECT,
        "project": PROJECT,
        "target": "production",
        "files": files,
        "projectSettings": {"framework": None},
    }).encode()
    deployment = call("POST", "/v13/deployments", token, scope, body, {"Content-Type": "application/json"})
    for _ in range(60):
        state = call("GET", f"/v13/deployments/{deployment['id']}", token, scope)
        if state["readyState"] in ("READY", "ERROR", "CANCELED"):
            break
        time.sleep(5)
    if state["readyState"] != "READY":
        raise SystemExit(f"Vercel 배포 {state['readyState']} · {deployment['id']}")
    return state


if __name__ == "__main__":
    result = publish(sys.argv[1], os.environ["VERCEL_TOKEN"], os.environ["VERCEL_SCOPE"])
    print(f"배포 완료 · {len(result.get('alias') or [])}개 주소 · https://{result['url']}")
