# Autonomous Jira delivery agent

Takes a Jira ticket for static-website work, builds it, verifies it in a real browser,
opens a pull request and transitions the ticket. One order in, one notification out.

Every run ends in exactly one of three states: **delivered**, **blocked with a named
reason**, or **failed**. A run that half-finishes and stays silent is the case this is
designed against.

## State of play

Built and working:

- the orchestrator, its gates, the stop rule and the three-dimensional budget
- sandboxed file tools with a byte-exact `edit_file`
- **Jira Cloud** — read a ticket, flatten its ADF description, pull acceptance criteria,
  download design images, comment, transition by resolved id
- **GitHub** — persistent clone, branch, commit, force-with-lease push, open a PR,
  plus a REST-only variant for repos with no runner
- **GitHub Actions** deployment watcher, Slack/Teams webhook notifications
- stubs for everything, so the pipeline runs with no credentials at all

- **LLM adapters** — Anthropic, OpenAI, Azure OpenAI and Ollama behind one interface,
  all with tool calling and image input, all on the standard library
- **Playwright verification** — serves the site, renders every page at each breakpoint,
  catches console errors and failed requests, runs axe, optionally Lighthouse, and
  screenshots everything
- **Visual review** — the reviewer is handed the ticket's design images next to the
  screenshots of what was built, so it compares what it can see rather than what the
  markup claims

Everything in the blueprint is now implemented.

```powershell
python -m agent selftest       # every offline test, no credentials needed
python -m agent demo           # watch a real model build a page locally
python -m agent check          # what is wired
python -m agent probe KAN-4    # call Jira and GitHub for real
python -m agent run KAN-4      # a run
```

## Setup

Python 3.10 or later. Commands below are PowerShell.

```powershell
python --version                  # 3.10+
python -m venv .venv
.\.venv\Scripts\Activate.ps1      # note the leading .\
pip install -e .
pip install playwright
playwright install chromium       # ~150MB, once
Copy-Item .env.example .env       # then fill it in
```

If `Activate.ps1` is blocked by execution policy, run this once in that window:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

`pip install -e .` makes `agent` importable, so no `PYTHONPATH` is needed. On
Command Prompt the activate line is `.venv\Scripts\activate` instead; on
macOS or Linux it is `source .venv/bin/activate`.

`config/agent.yaml` already points at `dipendermohan.atlassian.net` project KAN and
`dipendermohan-surfcode/FrontendDevelopment`.

Fill these in `.env`:

| Variable | Where it comes from |
|---|---|
| `JIRA_EMAIL` | the Atlassian account the bot uses |
| `JIRA_API_TOKEN` | id.atlassian.com → Security → API tokens |
| `GITHUB_TOKEN` | a fine-grained PAT with Contents: read/write and Pull requests: read/write |
| `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` | only when you switch `llm.provider` off `stub` |

Then:

```powershell
python -m agent probe KAN-4
```

That reads the ticket, reports how many acceptance criteria it found, lists the
transitions actually available from its current status, and clones the repo. Most first
failures are a token scope or a transition name that does not exist, and this finds both
in seconds.

Run the gate tests:

```powershell
python -m agent selftest       # no pytest required
python -m pytest tests -q      # if you prefer pytest: pip install -e ".[dev]"
```

## Testing, in order

Four rungs. Each needs more access than the last, so climb them in order — a failure
low down is cheap to diagnose, the same failure three rungs up is not.

### 1. Offline. No credentials, no network.

```powershell
python -m agent selftest
```

Runs every test with no pytest and no config. Proves the gates fire, the stop rule
works and all three LLM message translations are correct. If this fails on your
machine, nothing above it is worth trying.

### 2. The stub pipeline. Still no credentials.

```powershell
python -m agent check
python -m agent run WEB-101 --config config\agent.stub.yaml
```

Runs all ten steps against scripted providers: reads a fake ticket, plans, branches,
writes a page, verifies, gets a review, opens a fake PR, transitions, notifies.
Then read `runs/<run-id>/events.jsonl` — that file is how you will debug every real
run, so get familiar with it now.

### 3. Real systems, no model. Needs Jira and GitHub tokens.

```powershell
python -m agent probe KAN-4
```

Reads the ticket, counts the acceptance criteria it found, downloads design images,
lists the transitions actually reachable from that ticket's status, and clones the repo.
This is where first failures live: a token scope, a transition name that does not exist,
a default branch that is not `main`.

Expect to edit `config/agent.yaml` after this — particularly the `transitions:` block,
which must use your board's real status names.

### 4. A real run. Needs an LLM key as well.

Set `llm.provider` to a real vendor, then start on a ticket you do not mind being wrong:

```powershell
python -m agent run KAN-4
```

Watch `runs/<run-id>/events.jsonl` as it goes. A first real run that ends `blocked` with
a clear reason is a success, not a failure — it means the gates work.

## Turning gates off

Gates are the reason a run can be left unattended, so each one can be switched off
deliberately rather than worked around. Config:

```yaml
policy:
  ambiguity: ask        # or assume_and_record
  dry_run: false
  gates:
    ambiguity: true
    diff_size: true
    verify: true
    review: true
```

Or per run, which beats the config file:

```powershell
python -m agent run KAN-4 --dry-run                  # write files, push nothing
python -m agent run KAN-4 --ambiguity assume_and_record
python -m agent run KAN-4 --skip review              # repeatable
python -m agent run KAN-4 --skip all --no-pr         # everything off
```

`--dry-run` is the one to use while iterating: the agent reads the real ticket, builds
into the real clone and renders the real pages, but pushes nothing, opens no pull
request and leaves the ticket alone. The files are in `workspace/<repo>` for you to
inspect.

A run with gates off announces it at the top and records `gate_disabled` in the run log,
so a surprising result months later is traceable to the run that allowed it.

What each gate costs you when off:

| Gate | What stops being true |
|---|---|
| `ambiguity` | the agent invents answers to questions the ticket never settled |
| `diff_size` | scope creep reaches the pull request |
| `verify` | nothing renders the page; console errors and axe failures ship |
| `review` | no second opinion; the author model is the only judge of its own work |

`forbidden_paths` has no switch. Generated files and CI config always need a human.

## How it works

The agent is a loop. The model asks to call a tool, the orchestrator runs it, the result
goes back. Everything around that loop is what makes it safe to leave alone.

A run, step by step:

1. **Read** the ticket, its acceptance criteria and its design attachments.
2. **Plan** — restate scope as a checklist, post it to Jira. *Gate:* stop here if the
   ticket leaves something that would have to be invented and `ambiguity: ask`.
3. **Branch** from the configured base, transition the ticket to In Progress.
4. **Implement** — the author model edits files through sandboxed tools.
5. **Verify** — render the page, check console errors, breakpoints, accessibility,
   and compare against the design images. *Gate:* up to three repair attempts.
6. **Review** — a second model sees the diff, the ticket and the check results, but not
   the author's reasoning. *Gate:* up to two rounds, then block.
7. **Commit, push, open a PR.** Never merge.
8. **Deploy** via the repo's GitHub Actions workflow.
9. **Transition** the ticket, **notify**, finish.

## Layout

```
config/agent.yaml              one file per environment, secrets by reference only
src/agent/
  __main__.py                  CLI
  config.py                    typed config + secret resolution
  models.py                    domain types, no vendor names
  budget.py                    iteration / runtime / token caps
  tools.py                     sandboxed file tools the model may call
  prompts.py                   author and reviewer prompts
  orchestrator.py              the run, the gates, the stop rule
  runlog.py                    append-only JSONL log per run
  providers/
    base.py                    the six interfaces
    registry.py                config name -> class, the only place vendors are named
    stubs.py                   scripted everything, for running with no credentials
    tracker/jira.py            Jira Cloud REST v3
    scm/github.py              local clone + REST, and a REST-only variant
    deploy/github_pages.py     watches the repo's Actions workflow
    notify/webhook.py          Slack or Teams
    llm/anthropic_provider.py  Messages API
    llm/openai_provider.py     Chat Completions, public and Azure
    llm/ollama_provider.py     local models, no egress
    llm/_common.py             retry with backoff, shared translation helpers
  adf.py                       Atlassian Document Format in and out
  http.py                      stdlib HTTP, tokens never logged
tests/test_gates.py            one test per gate
tests/test_llm_adapters.py     message translation for all three vendors
tests/test_gates.py            one test per gate
runs/<run-id>/events.jsonl     written as it happens
```

## Design notes

**Nothing is hard-coded to a vendor.** The orchestrator imports only `providers/base.py`.
Swapping Claude for GPT, or GitHub for anything else, is a config edit plus one adapter.

**`edit_file` demands a byte-exact match.** A model writing patches from memory gets
whitespace and line endings wrong, so the failure has to be loud rather than silent.

**Three caps, not one.** A run can sit well inside its time limit while burning tokens in
a loop, so iterations, wall clock and tokens are all capped.

**Forbidden paths stop the run.** They are not silently skipped — the model must not learn
to route around the rule.

**A missing verifier is a hard error, not a downgrade.** If Playwright is not installed
the run refuses to start. Falling back to a stub that passes everything would mean opening
pull requests for pages nobody ever rendered. Set `verify.required: false` to override,
and the warning says plainly what you are giving up.

**The run log is written as it happens.** You cannot debug an unattended run by watching it.

**The GitHub token never lands on disk.** Putting it in the remote URL writes it into
`.git/config`, where it outlives the run. It goes through a per-command auth header instead.

**Transitions move by id, not name.** An unknown state name raises rather than quietly
doing nothing, because a silent no-op leaves a finished ticket in the wrong column.

**No vendor SDKs.** Every model and REST call goes through the standard library, so the
only dependency is PyYAML and "any LLM" means any LLM with an HTTP endpoint. Each adapter
translates one neutral message history into its vendor's shape; `tests/test_llm_adapters.py`
covers that translation, which is where these things actually break.

**The reviewer should be a different model from the author.** Set `llm.review` to another
vendor if you can. A second opinion from the same model, in the same mood, is worth less
than it looks.
