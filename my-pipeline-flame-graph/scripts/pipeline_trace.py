#!/usr/bin/env python3
"""Render a GitLab pipeline and its child pipelines as a trace-style flame graph.

Usage:
  pipeline_trace.py <pipeline-url | pipeline-id> [-R group/project] [--host HOST]
                    [--out-dir DIR]

Writes <out-dir>/pipeline-<id>.html (standalone page) and
<out-dir>/pipeline-<id>.widget.html (HTML fragment for an inline widget).
Prints a JSON summary with the total runtime and the critical path.
Requires an authenticated `glab`.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from urllib.parse import quote

# Mid-tone colours that read in light and dark mode. The root pipeline gets the
# first one; each child pipeline gets the next.
PALETTE = ["#7F77DD", "#1D9E75", "#D4537E", "#BA7517", "#378ADD", "#639922", "#D85A30", "#5F5E5A"]
ROOT_SPAN = "#888780"
# A predecessor counts as blocking if it finished no later than this after the job started.
SLACK = 5

JOB_FIELDS = """
  id name status startedAt finishedAt queuedDuration
  stage { name }
  previousStageJobsOrNeeds { nodes { ... on CiBuildNeed { name } ... on CiJob { name } } }
  downstreamPipeline { id iid project { fullPath } }
"""

QUERY = """
query($path: ID!, $iid: ID!, $after: String) {
  project(fullPath: $path) {
    pipeline(iid: $iid) {
      id iid status startedAt finishedAt
      jobs(first: 100, after: $after, retried: false) {
        pageInfo { hasNextPage endCursor }
        nodes { %s }
      }
    }
  }
}
""" % JOB_FIELDS


def glab_api(host, *args):
    env = dict(os.environ)
    if host:
        env["GITLAB_HOST"] = host
    out = subprocess.run(["glab", "api", *args], capture_output=True, text=True, env=env)
    if out.returncode != 0:
        sys.exit(f"glab api {' '.join(args[:1])} failed: {out.stderr.strip() or out.stdout.strip()}")
    data = json.loads(out.stdout)
    if isinstance(data, dict) and data.get("errors"):
        sys.exit(f"GraphQL error: {data['errors']}")
    return data


def parse_target(target, repo, host):
    m = re.match(r"https?://([^/]+)/(.+?)/-/pipelines/(\d+)", target)
    if m:
        return m.group(1), m.group(2), int(m.group(3))
    if not target.isdigit():
        sys.exit(f"Not a pipeline URL or ID: {target}")
    if not repo:
        repo, remote_host = repo_from_git()
        host = host or remote_host
    return host, repo, int(target)


def repo_from_git():
    out = subprocess.run(["git", "remote", "get-url", "origin"], capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit("A bare pipeline ID needs -R group/project or a git checkout with an origin remote.")
    url = out.stdout.strip()
    m = re.match(r"(?:\w+://)?(?:[^@/]+@)?([^/:]+)[:/](?:\d+/)?(.+?)(?:\.git)?$", url)
    if not m:
        sys.exit(f"Cannot parse origin remote: {url}")
    return m.group(2), m.group(1)


def ts(value):
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def fetch_pipeline(host, path, iid):
    jobs, after = [], None
    while True:
        args = ["graphql", "-f", f"query={QUERY}", "-f", f"path={path}", "-f", f"iid={iid}"]
        if after:
            args += ["-f", f"after={after}"]
        data = glab_api(host, *args)["data"]["project"]
        if not data or not data["pipeline"]:
            sys.exit(f"Pipeline iid {iid} not found in {path}")
        p = data["pipeline"]
        jobs += p["jobs"]["nodes"]
        page = p["jobs"]["pageInfo"]
        if not page["hasNextPage"]:
            break
        after = page["endCursor"]
    return p, jobs


def gid_num(gid):
    return int(str(gid).rsplit("/", 1)[-1])


def build(host, path, iid, now, via=None, depth=0, pipes=None):
    """Fetch a pipeline and, recursively, its child pipelines."""
    pipes = pipes if pipes is not None else []
    p, raw = fetch_pipeline(host, path, iid)
    pipe = {
        "id": gid_num(p["id"]),
        "project": path,
        "status": p["status"].lower(),
        "start": ts(p["startedAt"]),
        "end": ts(p["finishedAt"]) or now,
        "via": via,
        "color": PALETTE[len(pipes) % len(PALETTE)],
        "jobs": [],
    }
    pipes.append(pipe)
    for j in raw:
        if not j["startedAt"]:
            continue  # manual, skipped, or created but never run
        job = {
            "name": j["name"],
            "stage": j["stage"]["name"],
            "status": j["status"].lower(),
            "start": ts(j["startedAt"]),
            "end": ts(j["finishedAt"]) or now,
            "queued": j["queuedDuration"] or 0,
            "preds": [n["name"] for n in j["previousStageJobsOrNeeds"]["nodes"] if n.get("name")],
            "depth": depth + 1,
            "child": None,
            "crit": False,
        }
        dp = j.get("downstreamPipeline")
        if dp:
            job["child"] = build(host, dp["project"]["fullPath"], dp["iid"], now, j["name"], depth + 1, pipes)
        pipe["jobs"].append(job)
    return pipe


def mark_critical(pipe):
    """Walk back from the last job to finish, through the blocking predecessor of each job."""
    by_name = {j["name"]: j for j in pipe["jobs"]}
    if not pipe["jobs"]:
        return
    job = max(pipe["jobs"], key=lambda j: j["end"])
    while job and not job["crit"]:
        job["crit"] = True
        child = job["child"]
        # A bridge only carries the critical path when it waited for its child.
        if child and child["jobs"] and abs(child["end"] - job["end"]) <= 30:
            mark_critical(child)
        preds = [by_name[n] for n in job["preds"] if n in by_name and by_name[n]["end"] <= job["start"] + SLACK]
        job = max(preds, key=lambda j: j["end"], default=None)


def flatten(pipe, t0, rows):
    """Order rows trace-style: jobs by start time, each child pipeline under its bridge."""
    for j in sorted(pipe["jobs"], key=lambda j: (j["start"], j["name"])):
        rows.append({
            "n": j["name"], "d": j["depth"], "s": round(j["start"] - t0), "e": round(j["end"] - t0),
            "q": round(j["queued"]), "c": pipe["color"], "k": int(j["crit"]),
            "st": j["status"], "sg": j["stage"],
        })
        if j["child"]:
            flatten(j["child"], t0, rows)
    return rows


def critical_path(pipe):
    out = []
    for j in sorted(pipe["jobs"], key=lambda j: j["start"]):
        if j["crit"]:
            out.append({"pipeline": f"{pipe['project']}#{pipe['id']}", "job": j["name"],
                        "seconds": round(j["end"] - j["start"])})
            if j["child"]:
                out += critical_path(j["child"])
    return out


RENDER_JS = r"""
(function(){
const P=JSON.parse(document.getElementById('trace-data').textContent);
const R=P.rows, T=Math.max(1,P.total), LW=236, X1=612, RH=22, TOP=26, H=TOP+R.length*RH+8;
const sx=s=>LW+(s/T)*(X1-LW);
const fmt=s=>{const h=Math.floor(s/3600),m=Math.floor(s%3600/60),r=s%60;return h?`${h}h ${String(m).padStart(2,'0')}m`:m?`${m}m ${String(r).padStart(2,'0')}s`:`${r}s`;};
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const cut=(s,n)=>s.length>n?s.slice(0,n-1)+'…':s;
const step=[30,60,120,300,600,900,1800,3600,7200].find(v=>T/v<=9)||14400;
let g='';
for(let t=0;t<=T;t+=step){const x=sx(t);g+=`<line x1="${x}" y1="${TOP-6}" x2="${x}" y2="${H-6}" stroke="var(--border,#ddd)" stroke-width="0.5"/><text x="${x}" y="${TOP-12}" text-anchor="middle" style="font-size:11px;fill:var(--text-muted,#888)">${step<60?t+'s':t/60+'m'}</text>`;}
R.forEach((r,i)=>{
 const y=TOP+i*RH,cy=y+RH/2,x=sx(r.s),w=Math.max(2,sx(r.e)-x),d=r.e-r.s;
 if(i%2)g+=`<rect x="0" y="${y}" width="680" height="${RH}" fill="var(--surface-1,#f6f6f4)" opacity="0.5"/>`;
 g+=`<text x="${4+r.d*14}" y="${cy}" dominant-baseline="central" style="font-size:12px;fill:var(--text-primary,#222);font-weight:${r.d===0?500:400}"><title>${esc(r.n)}</title>${esc(cut(r.n,Math.floor((LW-8-r.d*14)/6.6)))}</text>`;
 if(r.q>=5){const qx=sx(Math.max(0,r.s-r.q));g+=`<rect x="${qx}" y="${y+8}" width="${Math.max(1,x-qx)}" height="${RH-16}" fill="${r.c}" opacity="0.3"><title>queued ${fmt(r.q)}</title></rect>`;}
 const fail=r.st==='failed'||r.st==='canceled';
 g+=`<rect x="${x}" y="${y+4}" width="${w}" height="${RH-8}" rx="3" fill="${r.c}" ${r.k?'stroke="var(--text-primary,#222)" stroke-width="1.5"':fail?'stroke="var(--text-secondary,#666)" stroke-width="1" opacity="0.85"':'opacity="0.85"'} ${fail?'stroke-dasharray="3 2"':''}><title>${esc(r.n)}${r.sg?' ['+esc(r.sg)+']':''}: ${fmt(d)} (+${fmt(r.s)} to +${fmt(r.e)})${r.q?', queued '+fmt(r.q):''}, ${r.st}</title></rect>`;
 const lbl=fmt(d)+(fail?' '+r.st:''),right=sx(r.e)+4,lw=lbl.length*6.2;
 g+=right+lw<=680?`<text x="${right}" y="${cy}" dominant-baseline="central" style="font-size:11px;fill:var(--text-secondary,#666)">${lbl}</text>`
  :`<text x="${x-4}" y="${cy}" text-anchor="end" dominant-baseline="central" style="font-size:11px;fill:var(--text-secondary,#666)">${lbl}</text>`;
});
document.getElementById('trace').innerHTML=`<svg width="100%" viewBox="0 0 680 ${H}" role="img" aria-label="Pipeline trace timeline">${g}</svg>`;
document.getElementById('trace-legend').innerHTML=P.legend.map(l=>`<span style="display:flex;align-items:center;gap:6px"><span style="width:12px;height:12px;border-radius:3px;background:${l.c}"></span>${esc(l.t)}</span>`).join('')+
 `<span style="display:flex;align-items:center;gap:6px"><span style="width:12px;height:12px;border-radius:3px;border:1.5px solid var(--text-primary,#222)"></span>critical path</span>`;
})();
"""

FRAGMENT = """<h2 class="sr-only">{title}</h2>
<div id="trace" style="padding:0.5rem 0"></div>
<div id="trace-legend" style="display:flex;flex-wrap:wrap;gap:16px;font-size:12px;color:var(--text-secondary,#666);margin-top:6px"></div>
<script type="application/json" id="trace-data">{data}</script>
<script>{js}</script>"""

PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>{title}</title>
<style>
:root{{--text-primary:#222;--text-secondary:#666;--text-muted:#888;--border:#ddd;--surface-1:#f3f2ee;color-scheme:light dark}}
@media (prefers-color-scheme:dark){{:root{{--text-primary:#eee;--text-secondary:#aaa;--text-muted:#888;--border:#444;--surface-1:#2a2a28}}body{{background:#1b1b1a}}}}
body{{font-family:-apple-system,system-ui,sans-serif;max-width:1100px;margin:24px auto;padding:0 16px;color:var(--text-primary)}}
.sr-only{{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)}}
h1{{font-size:18px;font-weight:500}} a{{color:inherit}}
</style></head><body>
<h1><a href="{url}">{title}</a></h1>
{fragment}
</body></html>"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", help="pipeline URL or numeric pipeline ID")
    ap.add_argument("-R", "--repo", help="group/project, needed for a bare ID outside a checkout")
    ap.add_argument("--host", help="GitLab host for a bare ID")
    ap.add_argument("--out-dir", default=".", help="directory for the HTML files")
    a = ap.parse_args()

    host, path, pid = parse_target(a.target, a.repo, a.host)
    rest = glab_api(host, f"projects/{quote(path, safe='')}/pipelines/{pid}")
    now = datetime.now(timezone.utc).timestamp()
    root = build(host, path, rest["iid"], now)
    mark_critical(root)

    t0 = root["start"] or min(j["start"] for j in root["jobs"])
    total = round(root["end"] - t0)
    pipes = []

    def collect(p):
        pipes.append(p)
        for j in p["jobs"]:
            if j["child"]:
                collect(j["child"])
    collect(root)

    name = path.rsplit("/", 1)[-1]
    rows = [{"n": f"{name} pipeline {pid}", "d": 0, "s": 0, "e": total, "q": 0, "c": ROOT_SPAN,
             "k": 1, "st": root["status"], "sg": ""}]
    flatten(root, t0, rows)
    legend = [{"c": p["color"], "t": f"{p['project'].rsplit('/', 1)[-1]} #{p['id']}" + (f" via {p['via']}" if p["via"] else "")}
              for p in pipes]

    title = f"{path} pipeline {pid}: trace of {len(rows) - 1} jobs over {total // 60}m {total % 60:02d}s"
    data = json.dumps({"total": total, "rows": rows, "legend": legend}).replace("</", "<\\/")
    fragment = FRAGMENT.format(title=title, data=data, js=RENDER_JS.strip())
    url = f"https://{host or 'gitlab.com'}/{path}/-/pipelines/{pid}"

    os.makedirs(a.out_dir, exist_ok=True)
    page_path = os.path.join(a.out_dir, f"pipeline-{pid}.html")
    widget_path = os.path.join(a.out_dir, f"pipeline-{pid}.widget.html")
    with open(page_path, "w") as f:
        f.write(PAGE.format(title=title, url=url, fragment=fragment))
    with open(widget_path, "w") as f:
        f.write(fragment)

    print(json.dumps({
        "pipeline": url,
        "status": root["status"],
        "total_seconds": total,
        "jobs": len(rows) - 1,
        "pipelines": [{"pipeline": f"{p['project']}#{p['id']}", "via": p["via"], "color": p["color"],
                       "seconds": round(p["end"] - p["start"]) if p["start"] else None} for p in pipes],
        "critical_path": critical_path(root),
        "page": os.path.abspath(page_path),
        "widget": os.path.abspath(widget_path),
    }, indent=2))


if __name__ == "__main__":
    main()
