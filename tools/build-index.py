#!/usr/bin/env python3
"""Build index.json for archive.certautopilot.com.

Reads two public sources, needs no checkout of the private CertAutoPilot repo:

  * the GitHub Releases of this repository tagged ``cap-os-v<version>``
    (CertAutoPilot OS: ISO, OVA, qcow2, manifests, SHA256SUMS + signature)
  * the tags of the public OCI package
    ``ghcr.io/cloudnativeworks/standalone/certautopilot`` (the versions
    ``get.sh --version=`` / ``update.sh --version=`` accept)

and writes one manifest, newest first by semantic version. The page
(index.html) renders only from this file.

Usage:
  python3 tools/build-index.py [--out index.json] [--repo owner/name]

GITHUB_TOKEN (optional) lifts the API rate limit; the workflow passes it.
Stdlib only.
"""

import argparse
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone

REPO = "CloudNativeWorks/certautopilot-archive"
OCI_REPO = "cloudnativeworks/standalone/certautopilot"
SIGNING_FINGERPRINT = "68FA 9CAD B2C0 5E10 4AE0 B1BB ECEF 4DC4 BC8D B41C"
RAW = "https://raw.githubusercontent.com/" + REPO + "/main/"
UA = "certautopilot-archive-index"


def get(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read(), resp.headers


def get_json(url, headers=None):
    body, hdrs = get(url, headers)
    return json.loads(body), hdrs


def semver_key(v):
    """Sort key: 1.7.10 above 1.7.9, a pre-release below its release."""
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)(?:-(.+))?$", v)
    if not m:
        return (-1, -1, -1, 0, v)
    major, minor, patch, pre = m.groups()
    return (int(major), int(minor), int(patch), 0 if pre else 1, pre or "")


def github_releases(repo):
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    url = f"https://api.github.com/repos/{repo}/releases?per_page=100"
    out = []
    while url:
        page, hdrs = get_json(url, headers)
        out.extend(page)
        url = None
        for part in (hdrs.get("Link") or "").split(","):
            if 'rel="next"' in part:
                url = part[part.find("<") + 1:part.find(">")]
    return out


def describe(name, version):
    """Type and one-line description of a CertAutoPilot OS release file."""
    n = name.lower()
    if n.endswith(".iso"):
        return "iso", "Installation image for bare metal and any hypervisor (BIOS and UEFI)"
    if n.endswith(".ova"):
        return "ova", "Virtual appliance for VMware vSphere / Workstation"
    if n.endswith(".qcow2"):
        return "qcow2", "Disk image for KVM, Proxmox and OpenStack"
    if n == "cap-live.manifest":
        return "manifest", "Package list of the ISO's live installer system"
    if n.endswith(".manifest"):
        return "manifest", "Package list of the installed appliance"
    if n == "sha256sums":
        return "checksums", "sha256 of every image and manifest in this release"
    if n == "sha256sums.asc":
        return "signature", "Detached GPG signature of SHA256SUMS"
    if n.endswith("signing.asc"):
        return "key", "CertAutoPilot OS release signing key (public)"
    return "other", ""


ORDER = {"iso": 0, "ova": 1, "qcow2": 2, "checksums": 3, "signature": 4, "key": 5, "manifest": 6, "other": 7}


def sums_from(assets):
    """sha256 values from the release's SHA256SUMS, for assets without a digest."""
    for a in assets:
        if a["name"] == "SHA256SUMS":
            body, _ = get(a["browser_download_url"])
            sums = {}
            for line in body.decode("utf-8", "replace").splitlines():
                parts = line.split()
                if len(parts) == 2 and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
                    sums[parts[1].lstrip("*")] = parts[0]
            return sums
    return {}


def bundled(body, label):
    m = re.search(r"^\*\s*" + re.escape(label) + r":\s*(\S+)\s*$", body or "", re.M)
    return m.group(1) if m else None


def os_releases(repo):
    out = []
    for rel in github_releases(repo):
        tag = rel.get("tag_name") or ""
        if rel.get("draft") or not tag.startswith("cap-os-v"):
            continue
        version = tag[len("cap-os-v"):]
        assets = rel.get("assets") or []
        sums = None
        files = []
        for a in assets:
            sha = (a.get("digest") or "").removeprefix("sha256:")
            if not re.fullmatch(r"[0-9a-f]{64}", sha):
                if sums is None:
                    sums = sums_from(assets)
                sha = sums.get(a["name"], "")
            ftype, desc = describe(a["name"], version)
            files.append({
                "name": a["name"],
                "type": ftype,
                "description": desc,
                "size": a.get("size", 0),
                "sha256": sha,
                "download_url": a["browser_download_url"],
            })
        files.sort(key=lambda f: (ORDER[f["type"]], f["name"]))
        body = rel.get("body") or ""
        out.append({
            "version": version,
            "tag": tag,
            "name": rel.get("name") or tag,
            "date": rel.get("published_at") or rel.get("created_at"),
            "prerelease": bool(rel.get("prerelease")),
            "release_url": rel.get("html_url"),
            "certautopilot": bundled(body, "CertAutoPilot"),
            "mongodb": bundled(body, "MongoDB"),
            "notes": body,
            "files": files,
        })
    out.sort(key=lambda r: semver_key(r["version"]), reverse=True)
    return out


def standalone_versions():
    q = urllib.parse.urlencode({"scope": f"repository:{OCI_REPO}:pull"})
    token, _ = get_json("https://ghcr.io/token?" + q)
    tags, _ = get_json(
        f"https://ghcr.io/v2/{OCI_REPO}/tags/list?n=10000",
        {"Authorization": "Bearer " + token["token"]},
    )
    versions = [t for t in tags.get("tags") or [] if re.fullmatch(r"\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?", t)]
    versions.sort(key=semver_key, reverse=True)
    return [{"version": v, "oci": f"ghcr.io/{OCI_REPO}:{v}"} for v in versions]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="index.json")
    ap.add_argument("--repo", default=REPO)
    args = ap.parse_args()

    index = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "signing_key_fingerprint": SIGNING_FINGERPRINT,
        "scripts": {
            "get_sh": RAW + "get.sh",
            "update_sh": RAW + "update.sh",
            "uninstall_sh": RAW + "uninstall.sh",
        },
        "os_releases": os_releases(args.repo),
        "standalone_releases": standalone_versions(),
    }
    if not index["os_releases"]:
        sys.exit("build-index: no cap-os-v* release found; refusing to publish an empty archive")
    # os_latest: the newest CertAutoPilot OS release (no pre-release). The
    # appliances read it (system os check / system os update, from 0.2.9 on)
    # and take the files of that release from os_releases.
    stable = [r for r in index["os_releases"] if not r["prerelease"]]
    index["os_latest"] = stable[0]["version"] if stable else None
    if not index["standalone_releases"]:
        sys.exit("build-index: no standalone version tag found on GHCR; refusing to publish")

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(index, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"build-index: {len(index['os_releases'])} OS releases, "
          f"{len(index['standalone_releases'])} standalone versions -> {args.out}")


if __name__ == "__main__":
    main()
