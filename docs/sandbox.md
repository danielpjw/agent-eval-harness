# Sandbox design: every Docker setting and why

This is the reference for how the runner isolates an agent. Each setting lists
what it does mechanically, why we use it, and what was checked. Values marked
**(guess)** are first picks that should be tuned once real tasks exist.

## Where the agent loop runs

The loop runs on the **host**, not inside the container. Each step:

1. Host sends the conversation to the model API and gets back a tool call.
2. Host executes that tool call *inside* the container (`docker exec`, or a
   tar copy for file reads/writes).
3. Host appends the result to the conversation and the trajectory, and repeats.

Why: the container has no network, so a loop inside it could not reach the
model API. It also keeps API keys off the sandbox entirely. The agent can only
touch what the five tools expose, and the tools only touch the container.

## The image (`docker/sandbox.Dockerfile`)

| Setting | What it does | Why |
|---|---|---|
| `FROM python:3.12-slim` **(guess: 3.12)** | Debian base with CPython, ~50 MB compressed. | Small, official, has coreutils (`timeout`). |
| `pip install pytest==<pinned>` | Installs pytest at **build** time. | At run time there is no network, so anything the tests need must already be in the image. Pinned so results are reproducible. |
| `useradd -u 1000 agent` + `USER agent` | Processes in the container run as an unprivileged user, not root. | Root in a container is the same uid 0 as root on the host kernel. Not running as root removes a large class of escape paths. |
| `WORKDIR /workspace`, owned by `agent` | Default directory for commands; the only place the agent's files live. | One known root makes path checks simple. |

## Container settings (passed to `docker.containers.run`)

| Setting (SDK name) | What it does mechanically | Why |
|---|---|---|
| `network_mode="none"` | The container gets its own network namespace with only the loopback interface `lo`. No route out exists. | The agent cannot download answers, call APIs, or exfiltrate anything. Checked: `socket.if_nameindex()` returns only `lo`; an HTTP request fails with `ENETUNREACH`. |
| `mem_limit="512m"` **(guess)** and `memswap_limit="512m"` | Sets the cgroup memory limit. When processes exceed it, the kernel's OOM killer kills one (exit code 137). Setting the swap limit equal to the memory limit means zero swap. | Stops a runaway test from taking the host down. Without the swap setting, the container could use extra swap and slow everything instead of failing fast. Checked: allocating 400 MB with a 128 MB limit exits with 137. |
| `nano_cpus=1_000_000_000` **(guess: 1 CPU)** | CFS quota: the container gets at most 1 CPU-second per wall-second, across all its processes. | Keeps parallel runs fair and one infinite loop from starving the others. |
| `pids_limit=256` **(guess)** | cgroup limit on the number of processes/threads. `fork()` fails with `EAGAIN` past the limit. | Stops fork bombs. Checked: with a limit of 32, spawning processes fails at 31 with `BlockingIOError`. |
| `cap_drop=["ALL"]` | Removes every Linux capability (e.g. `CAP_CHOWN`, `CAP_NET_RAW`) from the container's processes. | The agent never needs privileged kernel operations; dropping them shrinks the kernel attack surface. |
| `security_opt=["no-new-privileges"]` | Sets the `no_new_privs` bit: `execve` of a setuid binary cannot raise privileges. | Even if a setuid binary exists in the image, the agent cannot use it to become root. |
| `init=True` | Runs a tiny init (`tini`, shown as `docker-init`) as PID 1. It reaps orphaned processes and forwards signals. | Our PID 1 is otherwise `sleep infinity`, which never reaps zombies. Killed test processes would pile up and count against `pids_limit`. |
| `user="1000"` (also `USER agent` in the image) | Every process, including each `exec`, runs as uid 1000. | Same reason as the image's `USER` line; set in both places so neither can be forgotten. |
| `command=["sleep", "infinity"]`, `detach=True` | Starts the container and keeps it alive doing nothing. | The container is a long-lived workspace; each tool call is a separate `exec` into it. |
| No `volumes` / bind mounts | Nothing on the host filesystem is visible inside. Files go in and out as tar streams (`put_archive` / `get_archive`). | A bind mount would let the agent write straight into a host folder, and one wrong mount path could expose `tests_hidden/`. Copying makes it explicit what crosses the boundary. |
| No `environment` | No environment variables passed in. | API keys stay on the host. |
| `labels={"eval-harness": "1"}` | Tags the container. | If the harness crashes, `docker ps -a --filter label=eval-harness` finds leftovers to delete. |

### Why not `auto_remove=True`

`auto_remove` deletes the container the moment its main process exits. We need
the container to still exist *after* the agent submits, so we can copy the
final workspace out. So the runner removes it itself with
`container.remove(force=True)` in a `finally` block, which runs even when the
run errors or times out. That gives the same guarantee (no container survives
the run) without losing the workspace.

## Timeouts

| Timeout | How | Default |
|---|---|---|
| Per command | Every exec is wrapped as `timeout -k 5 <N> <cmd>`. `timeout` sends SIGTERM at N seconds and SIGKILL 5 s later; exit code 124 means it timed out. Docker's exec API has no timeout of its own, so it has to happen inside. | 60 s **(guess)** |
| Total run | The host loop checks wall-clock time before each model call and stops with `stop_reason="run_timeout"` when exceeded. | 15 min **(guess)** |

## What goes in and what comes out

- **In:** `src/` → `/workspace/src/`, `tests_visible/` → `/workspace/tests_visible/`.
  Nothing else from the task folder. `task.yaml`'s description goes to the model
  as the prompt, not into the container.
- **Out:** the whole `/workspace` → `runs/<run_id>/workspace/`. The agent's
  code runs inside the container (every `run_visible_tests` executes it), so
  it could plant a symlink such as `src/x -> /etc/passwd`. The host extracts
  the archive with Python's `tarfile` "data" filter, which refuses absolute
  paths, `..`, links pointing outside the destination, and device files.
  Refused entries are skipped and listed in `run.json` as `copy_out_skipped`.
- **Hidden tests never enter this container.** Grading copies the agent's final
  `src/` plus the *original* visible and hidden tests into a new, clean
  container (see the grader).

## A client-side detail

The Docker SDK talks to the daemon over HTTP with a 60 s socket timeout by
default. An `exec` that legitimately runs 60 s would then fail on the host
side with `ReadTimeout`. The sandbox creates its client with a timeout of
`command_timeout_s + 60` so the in-container `timeout` always fires first.

## Known limits (honest list)

- Containers share the host kernel. A kernel exploit would escape. Stronger
  isolation would use gVisor (`runtime="runsc"`) or a VM per run; out of scope
  for v1.
- The root filesystem is writable (only by the `agent` user's permissions).
  `read_only=True` plus a `tmpfs` for `/tmp` would tighten this; left for later.
- Disk usage inside the container is not capped.
