---
name: my-pipeline-flame-graph
version: 1.0.0
description: |
  Render a GitLab CI pipeline, and every trigger or child pipeline it starts,
  as a trace-style flame graph of job runtimes. Each pipeline gets its own
  colour and the critical path that sets the total runtime is outlined. Use
  when the user gives a pipeline URL or ID and asks for a flame graph, trace,
  timeline, or Gantt view of jobs, or asks why a pipeline is slow.
compatibility: claude-code cursor codex gemini-cli opencode
argument-hint: <pipeline-url | pipeline-id>
arguments: [pipeline]
---

# Pipeline Flame Graph

## Input

Accept `/my-pipeline-flame-graph <pipeline>`. `<pipeline>` (`$ARGUMENTS` /
`$pipeline`) is one of:

- A pipeline URL: `https://<host>/<group>/<project>/-/pipelines/<id>`.
- A numeric pipeline ID. The script then takes the project and host from the
  `origin` remote of the current directory. Outside a checkout, pass
  `-R <group>/<project> --host <host>`.

If no pipeline is given, ask for one and stop. If the user says "latest main
pipeline" without an ID, find it first:

```bash
glab api "projects/<url-encoded-path>/pipelines?ref=main&per_page=1"
```

## Generate

`glab` must be authenticated for the host. Write output to a scratch or
temporary directory, not into a repository:

```bash
python3 -I <skill-dir>/scripts/pipeline_trace.py <pipeline> --out-dir <scratch-dir>
```

The script:

1. Fetches the pipeline and its jobs through the GitLab GraphQL API. It skips
   retried attempts and jobs that never started (manual, skipped).
2. Follows each bridge job into its downstream pipeline, recursively.
3. Finds the critical path. It starts at the job that finished last, then
   steps back to the predecessor that finished latest. A predecessor is a
   `needs:` job, or a job in an earlier stage when the job has no `needs:`.
   It enters a child pipeline only when the bridge waited for that child.
4. Writes `pipeline-<id>.html` (a standalone page) and
   `pipeline-<id>.widget.html` (an HTML fragment), then prints a JSON summary.

## Show

- If the `show_widget` visualization tool is available, pass the contents of
  `pipeline-<id>.widget.html` verbatim as `widget_code`. Follow that tool's own
  setup rules first. Do not redraw or edit the graph by hand.
- If it is not available, give the user the absolute path of
  `pipeline-<id>.html`. On macOS, offer to `open` it.

How to read the graph:

- One row per job. Jobs of a child pipeline are indented under the bridge
  that started them.
- Bar colour shows which pipeline the job is in. The legend names each
  pipeline and the bridge that started it. The top grey row is the whole
  pipeline.
- Outlined bars are the critical path.
- A faint bar before a job is time it spent in the queue (5s or more).
- Dashed bars are jobs that failed or were canceled.
- Hover over a bar to see its stage, exact start and end, runtime, and status.

## Report

After the graph, write a short summary from the JSON output:

- Total runtime and status.
- The critical path as a chain of `job (runtime)`, with the pipeline of each
  job when it is a child pipeline.
- Up to three observations that the graph supports. For example: a job that
  waits for a whole stage because it has no `needs:`, a long gap between a
  predecessor finishing and a job starting, or a long job that is not on the
  critical path, so making it faster does not shorten the pipeline.

Do not repeat the graph as a table unless the user asks for one.
