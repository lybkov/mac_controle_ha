#!/usr/bin/env python3
"""Zero-Python macOS app discovery via JXA (osascript -l JavaScript) over SSH or locally."""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
from pathlib import Path

from ssh_probe import DEFAULT_CONFIG, DEFAULT_KNOWN_HOSTS, load_config, run_ssh_command

# Pure JXA payload: requires only built-in /usr/bin/osascript on the target Mac (no Python).
JXA_DISCOVER_SCRIPT = r"""
ObjC.import("AppKit");
ObjC.import("Foundation");

const fm = $.NSFileManager.defaultManager;
const home = ObjC.unwrap($.NSHomeDirectory());
const searchRoots = ["/Applications", home + "/Applications", "/System/Applications"];

const excludedPrefixes = ["/System/Library/", "/System/Volumes/", "/usr/", "/bin/", "/sbin/"];
const excludedIds = new Set([
  "com.apple.finder",
  "com.apple.dock",
  "com.apple.loginwindow",
  "com.apple.WindowManager",
  "com.apple.controlcenter",
  "com.apple.notificationcenterui",
  "com.apple.SystemUIServer",
  "com.apple.Spotlight",
  "com.apple.campo",
  "com.parallels.vm"
]);
const sleepInhibitorIds = new Set([
  "info.marcel-dierkes.KeepingYouAwake",
  "com.if.Amphetamine"
]);

function isExcludedPath(p) {
  for (const pref of excludedPrefixes) {
    if (p.startsWith(pref)) return true;
  }
  const parent = p.endsWith(".app") ? p.slice(0, -4) : p;
  return parent.includes(".app/") || parent.includes(".pvm/");
}

function isExcludedId(bid) {
  return !bid || excludedIds.has(bid) || bid.startsWith("com.parallels.winapp.");
}

function makeEntry(name, bid, path, running) {
  const entry = {
    name: name,
    bundle_id: bid,
    path: path,
    running: running,
    handler: bid === "com.parallels.desktop.console" ? "parallels" : "standard"
  };
  if (sleepInhibitorIds.has(bid)) {
    entry.close_last = true;
  }
  return entry;
}

const runningById = {};
const wsApps = ObjC.unwrap($.NSWorkspace.sharedWorkspace.runningApplications);
for (let i = 0; i < wsApps.length; i++) {
  const a = wsApps[i];
  const pol = Number(a.activationPolicy);
  if (pol !== 0 && pol !== 1) continue;
  const bid = ObjC.unwrap(a.bundleIdentifier) || "";
  const path = a.bundleURL ? (ObjC.unwrap(a.bundleURL.path) || "") : "";
  if (isExcludedId(bid) || isExcludedPath(path)) continue;
  runningById[bid] = {
    name: ObjC.unwrap(a.localizedName) || "",
    path: path
  };
}

function scanDir(dir, depth, out) {
  if (depth > 3) return;
  const isDir = Ref();
  if (!fm.fileExistsAtPathIsDirectory(dir, isDir) || !isDir[0]) return;
  const items = ObjC.unwrap(fm.contentsOfDirectoryAtPathError(dir, null)) || [];
  for (let i = 0; i < items.length; i++) {
    const item = ObjC.unwrap(items[i]);
    if (item.startsWith(".")) continue;
    const full = dir + "/" + item;
    if (item.endsWith(".app")) {
      out.push(full);
    } else {
      scanDir(full, depth + 1, out);
    }
  }
}

const appsById = {};
for (const root of searchRoots) {
  const bundles = [];
  scanDir(root, 0, bundles);
  for (const appPath of bundles) {
    if (isExcludedPath(appPath)) continue;
    const plist = $.NSDictionary.dictionaryWithContentsOfFile(appPath + "/Contents/Info.plist");
    if (!plist || plist.isNil()) continue;
    const bid = ObjC.unwrap(plist.objectForKey("CFBundleIdentifier")) || "";
    if (typeof bid !== "string" || isExcludedId(bid) || appsById[bid]) continue;
    const disp = ObjC.unwrap(plist.objectForKey("CFBundleDisplayName")) || ObjC.unwrap(plist.objectForKey("CFBundleName")) || appPath.split("/").pop().replace(/\.app$/, "");
    const runInfo = runningById[bid];
    appsById[bid] = makeEntry((runInfo && runInfo.name) ? runInfo.name : String(disp), bid, appPath, Boolean(runInfo));
  }
}

for (const bid of Object.keys(runningById)) {
  if (!appsById[bid] && runningById[bid].path.endsWith(".app")) {
    const p = runningById[bid].path;
    const n = runningById[bid].name || p.split("/").pop().replace(/\.app$/, "");
    appsById[bid] = makeEntry(n, bid, p, true);
  }
}

const list = Object.values(appsById).sort((a, b) => {
  if (a.running !== b.running) return a.running ? -1 : 1;
  return a.name.toLowerCase().localeCompare(b.name.toLowerCase());
});

JSON.stringify({ applications: list }, null, 2);
""".strip()


async def discover_via_ssh(cfg: dict, known_hosts: Path) -> dict:
    res = await run_ssh_command(
        cfg["host"],
        int(cfg.get("port", 22)),
        cfg["username"],
        cfg["password"],
        "/usr/bin/osascript -l JavaScript -",
        known_hosts,
        timeout=15.0,
        stdin_data=JXA_DISCOVER_SCRIPT,
    )
    if res.get("status") != "PASS":
        return res
    return json.loads(res["stdout"])


def discover_local() -> dict:
    proc = subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-"],
        input=JXA_DISCOVER_SCRIPT,
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    return json.loads(proc.stdout)


def main() -> int:
    parser = argparse.ArgumentParser(description="Discover macOS apps without Python on target")
    parser.add_argument("--ssh", action="store_true", help="Run discovery over SSH using mac_test_config.json")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--known-hosts", type=Path, default=DEFAULT_KNOWN_HOSTS)
    args = parser.parse_args()

    if args.ssh:
        cfg = load_config(args.config)
        data = asyncio.run(discover_via_ssh(cfg, args.known_hosts))
    else:
        data = discover_local()

    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 1 if data.get("status") == "ERROR" else 0


if __name__ == "__main__":
    raise SystemExit(main())
