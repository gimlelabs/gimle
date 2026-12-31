# Gimle

Submit Lean proofs, connect your own verification machines and coordinate
coding agents on mathematical problems. The hosted [Gimle workspace](https://app.gimlelabs.com)
is invite-only during beta. Reading results in a browser requires no installation.

| Command | What it does | What you need |
| --- | --- | --- |
| `gimle` | Submit work and read results | API key for hosted commands |
| `gimle-worker` | Verify Lean proofs with Glitnir | Worker key, Glitnir backend, Lean |
| `gimle-odin` | Run local coding agents for Prover and Research | Runner key and signed-in coding agents |

All three commands install together. You can run them on different machines.
The [Glitnir VS Code extension](https://github.com/gimlelabs/glitnir) is optional.

## Start with the CLI

On macOS or Linux, install [uv](https://docs.astral.sh/uv/). For the CLI
alone, run `uv tool install --python 3.12 .` from this checkout or replace
`.` with a checksum-verified release wheel. For local verification, use a
fresh directory containing the matching worker and Glitnir wheels from
[Setup](https://app.gimlelabs.com/account/setup). From that directory run

```sh
uv tool install --python 3.12 --with ./glitnir-*.whl ./gimle_worker-*.whl
export GIMLE_API_URL=https://api.gimlelabs.com
gimle doctor
```

Set the API address in each new terminal. Doctor checks local prerequisites
without contacting Gimle. You only need the tools for your chosen roles.

### Submit from the CLI

Run `gimle login` and enter the code in the Gimle browser window. Choose
which jobs this computer may run. Leave both options off for submissions only.
Check your account with `gimle whoami`. The CLI stores the approved credentials
in macOS Keychain or Linux Secret Service, separately for each server.
Glitnir can reuse this login in a local VS Code window. For manual setup use
`gimle login --api-key`. Custom servers use the manual prompt.
Use `gimle logout` to remove it locally and Setup to revoke it. On a headless
server supply `GIMLE_API_KEY` through your secret manager instead. An
environment key takes precedence. Never put keys in shell history or Git.

### Investigation preview

A matching local or staging Gimle API supports `gimle investigation`. Choose
that API with `GIMLE_API_URL` and use credentials for the same workspace.
These commands use HTTP directly. The preview is disabled in production.

Run this tank replay with Bash and jq. The flow reading of 11.7 L/min is
simulated and applies to this example only. Inspect the requested reading
before entering a value.

```bash
dataset=$(gimle investigation register --example tank | jq -er .dataset_id)
discovery=$(gimle investigation discover "$dataset" | jq -er .discovery_id)
case_id=$(gimle investigation create --discovery-id "$discovery" --example tank | jq -er .investigation_id)
gimle investigation verify "$case_id"
design=$(gimle investigation design "$case_id" --max-queries 1 | jq -er .design_id)
gimle investigation evidence "$design"
session=$(gimle investigation start "$design" | jq -er .session_id)
gimle investigation get "$case_id" --session-id "$session"
gimle investigation observe "$session" --expected-revision 0 --query-id flow_150 --unit Lpm --value 11.7
gimle investigation verify "$case_id" --session-id "$session"
```

Discovery ranks saved alternatives. The plan applies to eight recorded fits.
The final reading rules out all eight. Under the separate physical assumptions,
the last check returns a flow interval of 10.3 to 13.1 L/min at 160 L.
Use `get` to resume work started through the API or MCP. Each write prints a
request UUID on stderr. Supply it with `--request-id` for an exact retry.

For precomputed simulator outputs, skip discovery with
`gimle investigation create --archive archive.json --claim claim.json`.
A small example of each file follows.

```json
{
  "name": "example-1",
  "output_unit": "Lpm",
  "queries": [{"id": "probe", "slot": 1, "unit": "Lpm", "error": "0.1"}],
  "rows": [
    {"id": "A", "output": "9", "centers": {"probe": "1"}},
    {"id": "B", "output": "10", "centers": {"probe": "2"}}
  ]
}
```

```json
{"property": "output_below", "target": "10"}
```

The check compares each supplied output strictly against the target in the
declared unit. It covers only the supplied rows and assumes independent
absolute error bounds. Use at most 12 rows and six time-ordered probes.
Use decimal strings without exponent notation or trailing fractional zeros.

For a supported simulation study, request a fresh computation and a conditional
Lean proof. Include `--session-id` only for a compatible completed observation.
Poll with the returned run ID. Inspect the numerical premises and the
specific Lean theorems before interpreting the decision.

```bash
run_id=$(gimle investigation prove "$case_id" | jq -er .run_id)
gimle investigation proof "$case_id" "$run_id"
```

### Run in the background

Start the roles you approved during sign-in. Each worker receives only
its own credential. Environment keys take precedence. For a role you left
off, run `gimle login` again and select all the roles you want, or supply
a manual key at the prompt. Revoke old credentials in Setup.
Install the Lean toolchain below for Glitnir and sign in to Codex for Odin.

```sh
gimle start glitnir
gimle start odin
gimle status
```

Confirm connections in Setup and run a test check on the Glitnir worker.
Status shows local processes only. Each user can run one background process
per role and API address. Add `--project name=/absolute/path` to both start
commands for a prepared project. Add `--research` to Odin for research.
Review data sharing with `gimle-odin --help` before opting into automatic
planning or Claude Code. For unattended starts provide `GIMLE_WORKER_KEY`
or `GIMLE_ODIN_KEY` via a secret manager.

Run `gimle stop odin` and `gimle stop glitnir` to finish current assignments
and exit. After a reboot, start them again. To upgrade or roll back, wait
for stopped status, repeat the install command with `--reinstall` using the
chosen wheel pair, run doctor and restart. Keep the previous pair for rollback.
Use the foreground commands below to diagnose errors or run extra workers.

### Recover a connection

From v0.1.67 both roles report their worker version while polling. A running
worker retries network failures and temporary server errors with a delay of
up to a minute. After sleep, refresh Setup to see its latest contact. Run
`gimle status` and `gimle doctor` on the worker machine if it stays offline.

A denied key stops the role. Check your account access and API address
before replacing the key in Setup. For managed login services, stop and
disable the affected role before enabling it with the replacement key.
Reapply any project and agent options. Revoke the old key in Setup if it
is still active. The managed installer updates the login service launcher.

## Connect a verifier

With both wheels installed as above, install elan and run

```sh
elan toolchain install leanprover/lean4:v4.36.0
gimle-worker run --prompt-key
```

In Setup → Glitnir workers, create a worker key and save it before closing
the dialog. Paste it at the prompt, then refresh connections in Setup. On Linux the checker needs bubblewrap
and working unprivileged user namespaces. On macOS it uses Seatbelt.
Keep it running and select **Run test check** on that worker in Setup.

## Connect Odin

In another terminal set the API URL. Sign in
to the Codex CLI, create an Odin key in Setup, then run:

```sh
gimle-odin --prompt-key --codex --research
```

Omit `--research` for Prover only. To enable mixed research also install and
sign in to Claude Code with support for `--safe-mode` and `--effort low`.
Add `--claude-research` to the runner command and select mixed teams in the
workspace or add `--mixed` to `gimle odin research`. Codex still handles
the proof attempts in this example.
Research can use 2–4 teams, 0–4 extra discussion turns, 1–2 proposal slots per
team and 1–20 rounds. The upper bound per round is one comparison plus
`teams × (1 + exchanges + 2 × lemmas)` agent sessions. Review provider
usage before starting. A single runner processes assignments sequentially.
Use separate runner keys for concurrent teams.

To assign different approaches to the same problem, add one `--strategy`
per team to `gimle odin research`, in team order. For example, use
`--teams 2 --strategy "Factor the sum" --strategy "Study odd divisors"`.
Choose distinct single-line approaches of up to 400 characters. Team A keeps
the first approach and Team B the second across rounds, even when agents
switch. The comparison sees both approaches and can share findings in the
next round. This requires an API supporting strategies and an Odin research
runner at v0.1.31 or later. Omit the flags to let teams choose.

### Automatic team decomposition (development version 0.1.32)

Use a prepared Lean checkout and start the research runner with
`gimle-odin --codex --research --auto-plan --project proofs=. --prompt-key`.
Keep a Glitnir worker connected to the same project. With a saved
`Proof.lean` whose first line is an import, try

```sh
gimle odin research Proof.lean --project proofs --project-root . --after-line 1 \
  --problem 'Show both left and right addition by zero for natural numbers.' \
  --objective '∀ n : Nat, n + 0 = n ∧ 0 + n = n' \
  --decompose --teams 3 --role prover --role prover --role synthesis \
  --rounds 3 --proof-budget 4
```

The runner flag `--auto-plan` allows Codex to plan. On submission use
`--decompose` alone to have Codex assign the teams. You can provide one
strategy per team or let Odin use defaults. Include relevant imports in
the problem description. This planning call receives the problem,
objective, prover strategies, remaining budget and previous assignment
outcomes, without the contents of the checkout or team notebooks.

Each prover gets one closed assignment. Once Glitnir checks a proof, later
plans must preserve that assignment. Codex can revise unfinished ones
within the round and attempt limits. A failed planning turn leaves teams
taking notes only. Allow one attempt per prover and one for synthesis,
plus extra attempts for revisions. The next round after successful checks
combines the proofs. Extending a completed batch keeps assignments fixed.

With a v0.1.33 runner and a compatible API, Odin can split one stalled
assignment into two smaller lemmas when all other assignments are verified.
For two provers, allow at least two rounds and six attempts. After a
rejected proof or a reported lack of proof, the planner can spend four
remaining attempts on the two lemmas, the original assignment and the
final objective. Glitnir must accept each dependency before Odin uses it.
Teams record notes while the proof graph runs. The planner can also
replace a false conjecture.

### Run a research campaign

With v0.1.38, add `--studies 3 --rounds 2 --proof-budget 18` to an
`odin research` command with `--decompose` and an exact Lean objective.
This allows up to three studies, each with two rounds. All six rounds
share 18 proof attempts. Notebook and planning turns are additional.
Use at most five studies and 20 rounds in total.

Odin starts the next study only after a successful final comparison with
the objective still open and enough attempts for each prover plus synthesis.
It keeps the same problem, Lean context, limits and objective, starts new
notebooks and asks for a fresh plan. The previous comparison and checked
lemmas carry over. Pause before a round ends to add a note before continuing.
The study page links to the next study under the campaign progress.
The API returns `campaign.next` at a study boundary and `next` within a study.

### Reuse and recovery

With v0.1.37, add `--reuse-from ROUND_UUID` to `--decompose` to start
a separate study using one of your completed comparisons. Use the same
saved Lean context. Teams receive the shared comparison notes, typed
observations (including dead ends) and checked statements. Private notebooks
stay in the original study. Exact reusable proofs do not cost a new attempt.
The new study has its own budget.

With v0.1.36, each prover team can propose a fallback method during
review. At the round boundary Odin first considers the comparison's
recommendation. After rejection or a missing proof it can also use the
team's fallback. A worker interruption alone does not trigger a fallback.
Odin skips methods already tried by that team and keeps strategies distinct.

With v0.1.39 and a compatible API, the research director can focus on
one of two stalled assignments. For two provers, use automatic decomposition
with `--rounds 2 --proof-budget 7`. After two failed attempts, Codex chooses
which goal to split. Odin schedules two smaller lemmas and their parent,
one direct retry on the other branch and a final proof. If a conjecture
looks false, Codex can replace it instead. Five or six remaining attempts
allow one split. The eight-node graph limit also restricts four-prover
plans to one split. Other assignments must already be verified.

With v0.1.35, if two team assignments stall and all others have passed,
the planner can split both into two lemmas each. Allow two rounds and
nine attempts for two provers, or ten attempts for three. Four provers
would exceed the eight-goal limit. To work concurrently, start two
compatible runners with separate keys and allow at least two parallel
jobs. Each branch keeps its team's strategy. Its parent can start as soon
as both of its lemmas pass. The final proof waits for all parents.

With the v0.1.34 runner and a compatible API, if one of those two lemmas
stalls and its sibling passes, Odin can split the stalled lemma again.
For two provers, use at least `--rounds 3 --proof-budget 9`. The last
five attempts cover two new lemmas, the stalled lemma, the original
assignment and the final objective. Verified siblings cost no extra
attempts. Each graph can contain at most eight goals, including reused
proofs. This allows two splits with two or three provers and one split
with four provers.

### Adaptive rounds (development version 0.1.32)

Use `--adaptive` when you want the comparison agent to review evidence and
redirect teams in later rounds. Give each team a distinct strategy, set
`--objective` and `--proof-budget`, and leave `--auto-plan` off. For example,
add these options to a research submission in a prepared Lean project.

```sh
--teams 3 --rounds 2 --proof-budget 4 --adaptive \
  --objective '∀ n : Nat, n + 0 = n ∧ 0 + n = n' \
  --strategy 'Prove the left equality by reduction' \
  --strategy 'Prove the right equality by induction' \
  --role prover --role prover --role observer \
  --strategy 'Look for counterexamples in small cases'
```

Specify one `--role` per team in the same order as the strategies, or
omit all roles to make every team a prover. Choose at least two provers.
Observers contribute notes only. One optional `synthesis` team can also
contribute notes and its strategy guides the combined proof. Start a
role-aware research runner for these studies.

In open research with three or more attempts, Odin holds one for
combining proofs. Provers can use the last attempt if the next round
opens without a viable combination.

To assign the two halves of the example above, also pass these options.

```sh
--subgoal 'A=∀ n : Nat, n + 0 = n' --subgoal 'B=∀ n : Nat, 0 + n = n'
```

Supply one distinct single-line proposition per prover. Omit observers
and the optional synthesis team. Use `--lemmas 1` (the default) and allow
one attempt per prover plus one for synthesis. The API submits each
assigned proposition after review even if an agent suggests a different
lemma. Assignments carry over when strategies change.

Once every assignment has been checked, Odin supplies all of the checked
terms to the final proof in the next round. Choose at least two rounds
for automatic synthesis, or continue manually. The final attempt stays
reserved. Allow extra attempts and rounds for retries. Assigned studies
require an updated API and research runner and do not accept manual graphs.

The Codex comparison receives up to 2,000 characters of each eligible
checked team proof. It can describe the method, explain where an approach
stalled and suggest a replacement. These are agent judgments. Glitnir
verifies the Lean statements. A pause defers changes until continuation.

Without assignments, the comparison can nominate one checked result per team. If at least two
teams supply distinct eligible propositions, Odin can spend one remaining
attempt in the next round proving the original objective from them.
Glitnir checks the resulting proof with the actual prerequisite terms.
No extra budget is added. A successful check alone cannot establish that
every supplied lemma was necessary.

### Guided team proofs

For lemmas proposed by a guided team, run `gimle-odin --codex --research`
on a compatible API. Prover gets the team's approach and asks Codex to use
it or return no proof. Glitnir checks the theorem. To assess the method,
compare the requested approach with the Lean proof on the run page.
Different guided teams may each use a proof attempt on the same proposition
within a round, subject to the study budget and stopping conditions.
Shared graph goals and standalone submissions are unaffected.

Add `--max-parallel 2 --round-minutes 30` to `gimle odin research` for two
concurrent Odin jobs and a 30-minute deadline per round. Both flags are optional.
Use 1–8 jobs and 1–120 minutes. Each notebook turn or Prover run uses one slot.
Glitnir runs separately and its checks count toward elapsed time. The deadline
includes queueing and stops later rounds. Local agents may finish after the
deadline, but Gimle rejects late results. Older servers reject bounded submissions.

Add `--proof-budget 12` to share 12 proof attempts across all rounds,
including any extensions. Values from 1 to 320 are supported. Each queued
proof counts, including retries. Reusing verified results is free. Teams
can continue taking notes after the last attempt. The planner respects the
remaining budget when preparing a graph. Other teams can use attempts
between preview and submission.

With a compatible API, built-in research runners send numeric token counts
alongside results when available. Claude Code input includes cache reads
and writes. Codex input already includes cached tokens. Reported USD costs
are estimates and may cover only some calls. Missing prices stay unknown.
Local planning calls, lost assignments and older runners can leave gaps.
View totals in **Study usage** or the study JSON. Provider spending can continue after proof attempts run out.

Enable **Retry interrupted research turns once** when starting a problem,
or add `--retry-turns` to `gimle odin research` with CLI v0.1.19 or later.
Recovery is off by default. It applies to each round, including its final
comparison. A reported failure, revoked runner key or expired seven-minute
lease lets a compatible runner restart the turn with the same agent and
saved team notes. Unsaved work is lost. No retry starts after the two-hour
queue deadline. Completed turns and their Prover runs stay intact.

Each turn gets at most one retry. This raises the default round limit from
7 to 12 sessions, and the largest configuration from 37 to 66. Optional
proof graph attempts have a separate budget. If both attempts fail, the
other turns can continue. A failed comparison stops automatic rounds.

Odin Prover can run another trusted executable with `--agent NAME=/absolute/path`.
It receives JSON on stdin containing the theorem, proposition and optional project
file and insertion line. Write only a Lean proof term to stdout. Exit with
empty stdout if no proof was found.

## Use an existing Lean project

Build the needed imports in a trusted checkout. Add `--project proofs=/absolute/path`
to each worker and runner command using the appropriate local path. Use the same
project name, Lake manifest, toolchain and saved file. In a third terminal activate the client,
set the API URL and API key, then run from the project root:

```sh
gimle glitnir file Proof.lean --project proofs --project-root .
gimle odin research Proof.lean --project proofs --project-root . --after-line 1 \
  --problem "Find a bound on Nat.ofBits using the imported Batteries lemmas" \
  --teams 2 --exchanges 1 --lemmas 2 --rounds 2
```

The example assumes line 1 is `import Batteries.Data.Nat.Lemmas`. Set
`--objective` to an exact closed Lean proposition to stop after the round
that verifies it. Use the workspace to monitor, pause or resume a study.

Submissions send the saved source to Gimle. Codex can inspect the checkout.
Mixed research sends the problem, objective, file prefix, team notes, focus,
shared comparison, research memory and verified lemmas to Claude Code. Only use projects and
providers you trust. Agent processes inherit non-Gimle environment variables.
Use a dedicated account for runners and keep unrelated secrets out of it.

When the service enables research memory, the runner requests up to four
observations per turn. These may be claims, hypotheses, evidence, dead ends,
references or open questions. Other teams can read shared comparison entries
in later rounds. Only Glitnir can verify the exact Lean statement. Older
services continue to receive the original notes and review format.

## Export a verified Odin Research objective

Use the ID of the round that reached the exact Lean objective. From the
matching project checkout, with your API URL and key configured, run

```sh
gimle odin export "$STUDY" --project-root . --output ../proof-export
```

For a local Batteries dependency in the directory `batteries`, add
`--vendor batteries`. To include local imports, add `--include Extra.lean`
for each required source, including indirect imports. Keep their library
targets in the Lake configuration. Choose a new output directory each time.

The export contains the checked declaration in `GimleResult.lean`, including
any prerequisite proofs composed by Odin. It includes a pinned Lean toolchain,
Lake files, and `receipts.json` with the study, run and check IDs, original
candidate receipt and SHA-256 hashes of the build inputs. Team notebooks
and the remainder of the submitted file stay behind unless you explicitly
include that file. No agent or build runs during export.

Review the output before sharing or building. The checked prefix includes
comments. Lake settings and manifests may contain private information.
Vendoring copies all non-hidden Lean files under that dependency, including
tests, excluding nested Lake projects, along with Lake configuration, toolchain files and LICENSE or
LICENSE.md. Check redistribution rights and inspect code and dependencies.
On a separate machine with Elan installed, run

```sh
cd proof-export
lake build GimleResult
lake env lean GimleResult.lean
```

The receipt applies to the original candidate. A clean build tests whether
the exported package reproduces it. Run Glitnir on the exported file for a
fresh verification. For intermediate lemmas, use `gimle odin library`.

This first version supports standalone objectives and root-level
`lakefile.toml` projects with the insertion point immediately after imports.
Use Git dependencies locked to full revisions (network access may be needed)
or explicitly vendor direct subdirectories with their own `lakefile.toml`.
Projects needing generated files, native libraries or other build assets
may require additional manual packaging.

### Read the result in Glitnir

Add `--notebook` to place Glitnir Markdown cells around the original proof.

```sh
gimle odin export "$STUDY" --notebook --project-root . --output ../notebook
```

Open the output directory in VS Code and select `GimleResult.lean` in
Glitnir Notebooks. The notebook shows the objective, any direct prerequisites
recorded for the selected run in this round, the proof and how to check it.
The receipt still refers to the original candidate. Recheck the new file.

To include the original research question and this round's completed shared
comparison, also pass `--include-discussion`. This text can contain sensitive
information or conjectures. Review it before sharing. Private team steps and
owner instructions are never pulled in separately. The export only writes
local files.

## Explore a research round offline

Run `gimle odin report STUDY --output report.html` with your study ID and
open the new file in a browser. Select a goal to highlight its prerequisites.
Follow **Requires** or **Used by** to navigate the plan. Arrows represent
scheduled dependencies. They do not establish which lemmas a Lean proof used.

The snapshot records Odin's status at export time. Consult the original Glitnir
receipts for verification. The file includes theorem names, formal statements,
the objective and study and run IDs. Review these before sharing. It omits
team notes, the informal question, credentials and proof source. It makes no
network requests. Choose a new filename to capture a later snapshot.

## Reuse verified lemmas in a Lake project

Find the Glitnir check IDs under `attempts[].check_id` in
`gimle odin get RUN_ID`. Choose successful candidates with different
theorem names. Use a trusted project with the pinned Lean toolchain, a
saved Lake manifest and, for project candidates, the same saved source.
Choose an insertion point after imports, before local declarations.

```sh
gimle odin library "$CHECK_A" "$CHECK_B" --project-root .
```

This writes a versioned directory with one Lean module per check, an
`All.lean` import list and `receipts.json` with the original evidence.
Review every source file before building. The receipt covers the named
candidate in the worker's environment. Other code in a declaration block
can run during elaboration. Export alone does not run Lean.

1. Add the returned `lakefile_toml` stanza to your `lakefile.toml`, or register
   the same library name in `lakefile.lean`.
2. Paste the returned `import` line at the top of `Result.lean` and write
   a proof using the exported lemmas.
3. With Glitnir installed alongside the CLI, run the following in the trusted checkout.

```sh
gimle odin library "$CHECK_A" "$CHECK_B" --project-root . --recheck Result.lean
```

This builds the library with Lake and checks each module and the named
consumer with Glitnir. Run it again for each consumer after local dependencies
change. The manifest alone cannot detect edits inside a path dependency.
Changed source, manifest or toolchain may require fresh checks and a new
import. The CLI refuses to overwrite an edited version. It does not update
existing imports automatically.

### Watch a trusted project for edits

After exporting, reviewing and registering the library, run the following
from the checkout. This runs Lake and Lean code repeatedly. Only use it
where you trust everyone who can edit the files.

```sh
gimle odin library "$CHECK_A" "$CHECK_B" --project-root . --watch
```

The foreground watcher checks once and then polls every two seconds between
checks. It fingerprints local Lean sources, Lake configuration, manifest,
toolchain and versioned library files. It rediscovers direct and transitive
consumers after a change. Each completed check prints one JSON record.
A stale result means the previous evidence no longer applies. Restore the
files or export and review a new version. Stop with Ctrl+C.

Hidden directories such as `.lake` and dependencies outside the checkout
are outside the watch scope. Restart after changing those dependencies.
The watcher leaves hosted receipts and source files untouched.

### Recheck dependent proofs

After reviewing the export, register the library and your dependent modules
with Lake. Run this in the trusted project after a change, or add it to CI.

```sh
gimle odin library "$CHECK_A" "$CHECK_B" --project-root . --recheck-dependents
```

Lean resolves imports for each local source file. The command finds direct
and indirect imports of this exact library version, including imports of
individual lemmas. Lake rebuilds prerequisites, then Glitnir checks the
exported lemmas and each dependent file once in dependency order. The JSON
result lists `dependents` and `local_receipts`. A failed check, unresolved
import (even in an unrelated file), cycle among dependents, or empty selection
stops the command without a successful report.

The scan skips hidden files and directories, linked directories, nested Lake
packages and the root Lake configuration. Keep the checkout unchanged during
the scan. When replacing a library, review and migrate imports first. Files
still using the previous version are outside the new version's results.
This command runs on demand and checks files in the current environment.
It cannot establish that a changed dependency preserves a proposition's meaning.

With the pinned toolchain available, run `GIMLE_TEST_LAKE=1 uv run pytest`
to include the dependency breakage and recovery test.

## Give your agent the Gimle research skill

[Read the skill](skills/gimle-research/SKILL.md) or copy the entire
`skills/gimle-research` folder, including its helper, into your agent's
skills directory. For Codex, run this from a checkout of this repository
when you have no existing installation at the destination.

```sh
mkdir -p ~/.codex/skills
cp -R skills/gimle-research ~/.codex/skills/
```

Start a fresh session. Try asking “Use $gimle-research to plan two
independent approaches to bounding Nat.ofBits. Do not start a run.”
Planning needs no account. For live work, use a client environment with
the API URL and CLI key already configured. Keep credentials out of chat.
The skill is distributed separately from the wheel and the Setup bundle.

## Development

Run `uv sync --locked`, then `uv run pytest`, `uv run ruff check` and
`uv run ruff format --check`. See [the release procedure](RELEASING.md).

## License

The Gimle client is available under the [MIT License](LICENSE).

### Plan an Odin Research round

For an open round with a formal objective, preview a plan before comparison starts.
This requires a Gimle API with verified reuse support.

```sh
gimle odin plan "$STUDY" --codex > plan.json
cat plan.json
gimle odin plan "$STUDY" --submit-file plan.json
```

For unattended planning, use `gimle odin plan "$STUDY" --codex --submit`.
This generates a fresh plan. Both paths return the existing graph on retry.
Use the same `--max-nodes` for preview and submission (default 4, maximum 8).
An exact verified objective skips Codex. Otherwise the signed-in Codex CLI
receives the problem, objective, eligible verified propositions and node limit.
Each new goal gets one Codex attempt in addition to the research team budget.

### Let your Odin runner plan proofs

With a compatible API and v0.1.28 or newer, keep your Glitnir worker running
and start a Codex runner with automatic planning enabled. For a prepared
project called `proofs`, run this at its root.

```sh
gimle-odin --prompt-key --codex --research --auto-plan --project proofs=.
```

In another terminal submit a study, or select **Plan proofs automatically
with Codex** in Odin Research for a standalone Lean objective.

```sh
gimle odin research Proof.lean --project proofs --project-root . --after-line 1 \
  --problem "Prove the two identities for natural numbers." \
  --objective '∀ n : Nat, n + 0 = n ∧ n * 1 = n' \
  --auto-plan --proof-budget 6 --rounds 2
```

The submit command can exit immediately. Each round starts with a planning
turn on one opted-in runner. Codex receives the problem, objective, eligible
verified propositions and prior graph outcomes. Add `--share-comparison` to
the study to include the preceding comparison, which can quote private notes.
Team notebooks and saved source are excluded from the planning prompt.
Research and proof turns retain their usual context.

With runner-managed planning in v0.1.29, Codex can distinguish a rejected
proof from a missing proof or unavailable checker. It receives short failure
categories and the previous graph’s dependency indices. Raw diagnostics
and proof bodies are excluded. The standalone planner keeps its existing
status-only feedback.

Each graph has up to four goals including the exact objective. Each new goal
gets one proof attempt. Reused proofs cost no attempts. Planning calls can
incur provider costs separately. With `--retry-turns`, a failed planning turn
can retry once. If planning fails, teams can still propose lemmas.
Pausing takes effect after the current round. Resuming within the original
round limit preserves planning. Extending the study beyond that limit turns
planning off. The runner skips planning when the proof budget runs out.

### Follow automatic research rounds

With client 0.1.27 or newer, start a study with a formal objective, automatic
rounds and a shared proof budget (for example `--rounds 3 --proof-budget 12`).
Keep the research runner and Glitnir worker running. In another terminal, run

```sh
gimle odin plan "$STUDY" --codex --submit --follow-rounds 3 --max-attempts 4
```

The local planner follows up to three rounds including the one you name (1–20).
It leaves existing graphs alone and submits at most one graph per round, before
the comparison begins. It never creates a round or follows a manual extension.
The attempt cap applies per graph. The study budget covers proof attempts across
all teams and rounds. Planning calls to Codex are separate and may incur costs.

Starting with the second round followed by this command, Codex also receives
the preceding graph’s propositions and outcomes. Add `--share-comparison` to
send the preceding shared comparison too. It can quote private team notes.
The planner does not send team notebooks or owner guidance directly.

Progress goes to stderr. The final JSON lists submitted round IDs and the stop
reason. The command polls every 15 seconds for up to two hours per round and
exits after the last submission, without waiting for the final verdict. It stops
on a pause, cancellation, timeout, solved objective or exhausted proof budget.
It checks again just before submission. A pause requested during submission
can still allow the current round to finish. Interrupting the CLI leaves
submitted work running. Restart from the desired round with a new round limit.
Feedback starts again at the first transition the command follows.

### Retry a failed proof

With a compatible API and a v0.1.17 or newer runner using `--codex`, add
`--retry-failed` to allow a second attempt for each new goal. Use the same
flag when submitting a saved preview.

```sh
gimle odin plan "$STUDY" --codex --retry-failed > plan.json
# Review the goals and their max_attempts before submitting.
gimle odin plan "$STUDY" --submit-file plan.json --retry-failed
```

Allow up to four new goals with retries (eight proof attempts in total).
A rejected proof or interrupted run can go to another compatible runner
before the round expires. Codex receives a failure category and a request
to change strategy. Raw diagnostics stay out of the prompt. Odin links the
first attempt in the study. A changed project or unavailable checker needs
attention before trying again. Repeating the command cannot change a plan
already submitted.

### Switch proof agents after a failure

With a compatible server and Gimle v0.1.18 or newer, sign in to both Codex
and Claude Code, then start a runner in a separate terminal. Add the same
`--project NAME=ROOT` as your Glitnir worker for a Lake study.

```sh
gimle-odin --codex --claude-proofs --prompt-key
```

Choose the first prover when previewing the plan. Review the saved file,
then repeat the same order when submitting it.

```sh
gimle odin plan "$STUDY" --codex --proof-order codex-first > plan.json
gimle odin plan "$STUDY" --submit-file plan.json --proof-order codex-first
```

Use `claude-first` in both commands to reverse the order. Codex still
plans the goals. Each new goal gets one attempt and at most one retry
with the other agent after an eligible failure. An unclaimed paired job
expires without switching. The eight-attempt limit still applies.

For adaptive selection with v0.1.20, use the same options for preview and submission.

```sh
gimle odin plan "$STUDY" --codex --proof-order adaptive --max-attempts 4 > plan.json
gimle odin plan "$STUDY" --submit-file plan.json --proof-order adaptive --max-attempts 4
```

Odin counts verified goals from paired attempts in the previous round of
this study. A successful retry counts for the second agent. Reused results
and solo attempts do not count. The agent with more wins starts each new
goal. Codex starts on a tie or when there is no history. The preview shows
the chosen order. If that choice changes before submission, review a new
preview. Existing graphs keep their original order.

The CLI reserves both attempts for each paired goal, so four attempts
allow two new goals plus any reused proofs within the node limit.
The default is eight attempts per graph. This limit excludes planning,
notebook turns and other graphs. It does not cap time or spending.

Only enable this for material you can share with both providers.
Codex has read-only project access. Claude Code runs without tools and
receives the theorem name, goal, prerequisite statements, saved file path
and contents through the insertion line, plus a failure category on retry.
The proof flag leaves the ordinary runner roster unchanged. Access to
team notebooks requires separate research flags.

### Reuse verified goals

Reuse links an earlier Glitnir result in this study with the same saved context.
It does not replay changed local imports or put theorem names in scope.
On servers supporting composition, Prover receives the prerequisite statements as
hypotheses in dependency order. Gimle applies its answer to the checked terms.
Glitnir checks the resulting proof against the original goal. Older servers
only gate scheduling. The graph does not modify the source checkout.


## Persistent Odin research projects

Create a project once and use its returned ID for related studies. In the
web app, open Odin Research and choose **Manage projects and search memory**.

```sh
gimle odin projects --create "Binary words"
gimle odin projects
gimle odin note "$PROJECT_ID" "Try induction on the word length" --kind conjecture
gimle odin memory "induction"
gimle odin memory "induction" --research-project "$PROJECT_ID"
gimle odin research Proof.lean --project proofs --project-root . --after-line 1 \
  --research-project "$PROJECT_ID" --problem "Bound the value of a binary word"
```

Use the research project ID to group studies and campaigns. The separate
`--project` argument still identifies your prepared Lake checkout.
Omit `--research-project` for a standalone study. Search returns up to 50
entries per page. Use `--offset 50` for the next page. You can record a
`note`, `conjecture`, `counterexample`, `dead_end`, `reference` or `question`.

Choosing a project shares the four most recent owner notes with the agents
at the start of each study, including subsequent campaign studies. Never
include secrets. The owner can search team reports, but automatic sharing
uses the latest matching successful comparison and checked lemmas.
A matching Lean context includes the saved source, insertion line and Lake
project identity. Odin considers up to 256 completed runs, preferring
exact objective matches, and retains up to 32 different checked propositions.
A previously checked exact objective requires no new proof attempt.
Observations never count as verification.

### Review a verified objective in Glitnir

Run `gimle odin export STUDY_ID --output ./review --open-vscode` with a new output directory. For a Lake study, also pass `--project-root PATH` for the matching checkout. This creates a notebook and opens just `GimleResult.lean` using the VS Code `code` command. Choose **Open in Glitnir** in VS Code. Review the project before building it. The original receipt covers the original candidate. Check the exported file again to verify your local copy.

### Measure Glitnir verification locally

With the Glitnir checker and pinned Lean toolchain installed, run
`gimle-worker benchmark --runs 3`. This checks the same built-in theorem
two to five times without submitting a job or reading a worker key. The
JSON lists each elapsed time in milliseconds, including checker startup,
and the source and environment hashes. The command fails if a check fails
or the environment changes. Existing compiled imports may be warm on
the first run. These observations are local timings, independent of credits.

While watching a trusted library, Gimle remembers resolved import edges
in memory. The `import_cache_hits` count reports how many unchanged files
avoided a Lean dependency query. On each watched edit Gimle checks the
source path and module inventory, invalidating edges on additions, removals
or Lake configuration changes. Untracked symlinks disable reuse. The watcher
still asks Glitnir to check the library and its dependents. Restart the
watch after editing external packages outside the watched tree.

## Shared imports for Glitnir workers

Use a Glitnir backend that includes `glitnir.lean.shared_build`. Follow the
backend README to prepare a trusted project on each machine and provision
a signed import receipt. Start the worker with a read-only cache mount and
its own local OpenSSH allowed_signers file.

```sh
export GLITNIR_SHARED_CACHE=/mnt/team/glitnir
export GLITNIR_CACHE_SIGNERS=/etc/glitnir/cache.allowed
gimle-worker run --prompt-key --project example=/work/project
```

Only these two absolute cache paths pass to the headless checker. The worker
does not forward a signing key. Odin candidates for the same project use
the same checking path. Each candidate is still checked individually.
Leave the variables unset to keep checking with the local cache only.
