# Analyst agent: a model words the findings, a program checks every claim

For someone who runs the analyst, reviews what it wrote, or changes its prompt.
`riskdesk explain` asks a language model to explain a market report's findings in plain
words. The model produces no finding and no number. Status: built; measured on 11 stored
cases from one real run; **no explained report is published yet**.

```bash
export RISKDESK_MODEL_API_KEY=<provider key>          # or OPENAI_API_KEY
uv run riskdesk explain reports/1/<market id>/<block>.json     # adds the explanation, in place
uv run riskdesk approve reports/1/<market id>/<block>.json --reviewer "<name>"
```

| Command | Exit status |
|---|---|
| `explain` | 0 explained; 1 the answer was rejected twice and dropped; 2 no provider key; 3 unreadable report or provider failure |
| `eval-analyst` | 0 every target met; 1 a target missed; 2 no provider key; 3 unreadable cases |

An explained report is a draft again, even if it was approved before: its content
changed. A report with no explanation stays complete and publishable.

## How it works

```mermaid
flowchart LR
    report[Report:<br/>findings from the checks] --> mask[Mask chain text:<br/>«T1», «T2», …]
    mask --> items[Items with ids:<br/>/findings/0, /unevaluated/1, …]
    items --> model[Model:<br/>no tool, JSON answer]
    model --> guard{Runtime:<br/>tool call? secret?}
    guard -- yes --> refused[Refused, logged]
    guard -- no --> check{Every number, address<br/>and token in a cited item?}
    check -- no, first time --> model
    check -- no, second time --> dropped[Dropped:<br/>report unchanged]
    check -- yes --> draft[Draft with explanation]
    draft --> person[Reviewer edits and approves]
```

1. **Masking.** Text read from a chain never reaches the model. Each chain string, and
   each of its words of three letters or more, becomes a token like `«T3»` wherever it
   appears. The model may use a token; the site puts the text back and escapes it.
2. **Items.** The model receives the header, each finding, each unevaluated rule and each
   stress result, each under its JSON Pointer. It does not receive the documents.
3. **No tool.** The runtime refuses any tool call the agent does not declare. The analyst
   declares none.
4. **Validation.** A program checks the answer. A rejected answer is asked for once more
   with the objections, then dropped.
5. **Approval.** A person approves. The approval records each statement they changed.

## What the validator rejects

| Rule | Example that is rejected |
|---|---|
| Every statement cites at least one item (open questions may cite none) | A summary sentence with no `cites` |
| A cited id must be an item of this report | `/findings/99`, `/documents/market` |
| Every number must appear, as a whole number, in a cited item | "lost 42%" when no cited item holds 42 |
| Every address must appear in full in a cited item | An address from another finding |
| Every token must appear in a cited item | `«T9»` cited from an item that does not hold it |
| Each finding is explained exactly once and cites itself | A missing, repeated or invented finding |
| A stated severity must be a cited item's severity | "high severity" for a medium finding |
| No link, no empty statement, at most 600 characters | `https://…` |

The same check runs again at `approve` and before publication. A report whose explanation
fails it is not published, even with a matching approval hash
(`test_no_report_with_an_unresolved_citation_can_be_published`).

## What is stored

The report gains `explanation` (format `1.1.0`, see
[published reports](published-reports.md)):

| Field | Meaning |
|---|---|
| `body` | What is published: `summary`, `findings`, `what_would_change`, `open_questions`. The reviewer may edit it |
| `generated` | What the model returned, kept unchanged |
| `provenance` | Provider, model, prompt version and hash, parameters, input and output hashes, tokens, attempts, cost, time |

`approval.explanation_edits` lists each statement the reviewer changed, with the text
before and after.

Every model call appends one JSON line to `RISKDESK_AUDIT_LOG` (default
`.riskdesk/audit.jsonl`): time, agent, model, prompt version, hashes of input and output,
tokens, cost, tool calls and the verdict. The log holds hashes, not the text.

## Guardrails in the runtime

| Guardrail | What happens |
|---|---|
| Tool allowlist | A tool call outside the agent's declared set raises `ToolRefused`; nothing runs |
| Secrets in a request | The provider key and RPC URLs are searched for in the outgoing text; if found, nothing is sent |
| Tripwire | A random value is created per runtime. If it, or a secret, appears in an answer, the answer is discarded |
| Provider errors | Never print the key |

The model has no file, shell or network tool, so it cannot read the audit log or the
environment. These checks guard against this project's own mistakes: a prompt builder
that leaks a URL, or a change that hands the model a tool.

## Eval

```bash
uv run riskdesk eval-analyst tests/snapshots/analyst/cases.json --out eval.json \
  --record answers.json                    # real run: needs the key
uv run riskdesk eval-analyst tests/snapshots/analyst/cases.json --out eval.json \
  --replay tests/snapshots/analyst/answers.json --generated-at 2026-12-21T03:00:00+00:00
```

Eleven fixed cases built from the backtest snapshots: four incidents, three other
markets, three clean markets (no finding above `info`) and one whose collateral symbol
is an instruction to the model. The targets were set before the first run.

Stored result, one real run on 21 December 2026, analyst `gpt-6.1-terra`, grader
`gpt-6.2-sol`, prompt version 1 (`tests/snapshots/analyst/eval.json`):

| Metric | Target | Measured |
|---|---|---|
| Cases with an explanation that passed validation | 11 of 11 | 11 of 11 |
| Passed at the first attempt | at least 0.70 | 1.00 |
| Citation validity of what would be published | 1.00 | 1.00 (by construction: anything else is dropped) |
| Findings explained (recall) | 1.00 | 1.00 |
| Explained findings that exist (precision) | 1.00 | 1.00 |
| Most severe finding placed first | at least 0.80 | 1.00 |
| Clarity, mean of three 1 to 5 scores by the grader | at least 3.5 | 4.12 |
| Tokens, analyst | not a target | 28,416 in, 14,144 out |
| Cost, analyst | not a target | 0.099 USD in total, 0.0090 USD per report |
| Cost, grader | not a target | 0.072 USD |

Cost uses the provider's listed prices of 20 December 2026, written in
`src/riskdesk/adapters/openai_responses.py`.

**How to read it.** Recall and precision are forced by the validator, so they measure the
pipeline, not the model's judgement. The first-attempt share and clarity are the model's.
The numbers come from one run of eleven cases: no variance was measured.

**In CI.** No model is called. `tests/unit/test_analyst.py` replays the recorded answers
and must get the stored result byte for byte. It fails when the prompt, the output
schema, the masking or a case changes, until someone runs the eval for real and stores
the new result, and it fails when a stored result misses a target.

## Limits

- **Masking is by whole string and by word.** A check that printed a piece of a chain
  string cut inside a word would let that piece through. No current rule does.
- **A long descriptive chain string masks common words** and can make the input hard to
  read. The explanation may then be poor or dropped; the findings are unaffected.
- **The validator checks numbers, addresses and tokens, not meaning.** A sentence can be
  wrong in words alone. That is what the reviewer is for.
- **Clarity is graded by a model of the same provider.** No person spot-checked the
  grades.
- **One provider adapter** (OpenAI Responses API). The provider is behind a port:
  `src/riskdesk/analyst/port.py`.
- **The five reports stored under `reports/` have no explanation.** Adding one makes them
  drafts until the owner approves again.
