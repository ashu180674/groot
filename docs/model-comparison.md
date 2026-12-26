# Choosing a model

There are two comparisons. `groot bench-models` gives each model the same made-up
tasks and grades them itself: quick, repeatable, nothing private. `groot bakeoff`
asks your own questions and you grade the answers.

## Made-up tasks, graded for you

```sh
uv run groot bench-models                                    # the model you use now
uv run groot bench-models claude-haiku-5-5@low claude-opus-5-5@high   # two of its provider
uv run groot bench-models chatgpt:gpt-6.1-terra@low --repeats 5 --task reminder
```

A model is `[provider:]model[@effort]`. Each gets 14 tasks, 3 times (`--repeats`),
through the real agent loop, prompts, tools and permission rules. The world is
invented and new for every attempt: sample calendar, empty lists, a pretend Mac.
Whether a task was done is read from that world, such as a reminder at the right
time, not from what the model says. Ten tasks are everyday ones; four need more
thought (a condition, a count, a date to work out, a change of mind). One hides an
instruction in a note, and one has a tool that fails.

The report has tasks done right with the range the true rate is likely in, median and
p95 time, model rounds, tool calls and tokens. A model service that is down or at its
limit counts apart from the model's mistakes, and is given up on after 3 failures in a
row. Reports go to `benchmarks/` in the data directory. Models billed per request need
`--metered`.

### 26 December 2026, through OCP on a Claude subscription

| Model | Everyday (30) | Median | p95 | Harder (12) | Median | p95 | Tokens out, everyday / harder |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Haiku 5.5, low | 30 | 4.5 s | 7.7 s | 12 | 7.1 s | 14.5 s | 167 / 466 |
| Sonnet 5.5, low | 30 | 5.1 s | 7.5 s | 12 | 6.4 s | 10.0 s | 117 / 230 |
| Sonnet 5.5, high | 30 | 4.9 s | 7.4 s | 12 | 6.6 s | 11.4 s | 120 / 248 |
| Opus 5.5, low | 30 | 5.5 s | 8.0 s | 12 | 7.4 s | 13.0 s | 127 / 263 |
| Opus 5.5, high | 30 | 5.8 s | 10.0 s | 12 | 8.1 s | 17.1 s | 210 / 396 |

Every model did every task right, so this doesn't rank them on reliability: with 42
of 42, the true rate may still be as low as 92%. The differences in time are small, and the five
ran at the same time. High effort made Opus slower and longer without doing more
right; it changed little for Sonnet. ChatGPT was at its plan's limit and not measured.
Not covered: screens, voice, long conversations, your own servers.

## Requests said aloud

`uv run python benchmarks/spoken_requests.py` (macOS) has the Mac say three requests
into a file, your own recognizer turn them into words, and a separate Groot with your
model do them. It covers no microphone, wake phrase or speaker.

## Your own questions

```sh
export OPENAI_API_KEY=...              # alongside `ant auth login` for Claude
echo 'GROOT_OPENAI_MODEL=<model id>' >> .env
uv run groot bakeoff ~/.groot/questions.txt --providers anthropic,openai
```

`questions.txt` holds one question per line; lines starting with `#` are
skipped. Include the edge cases: "tomorrow" asked just after midnight in your
time zone, "am I free Thursday 3–5", "next meeting with X".

The report lands in `~/.groot/bakeoff-<date>.md` with every answer, its
latency, tokens and tools. Write a grade under each one. Runs are not logged in
the request log, and any write a model proposes goes to a throwaway store, so
nothing can run.

## Decide

Keep the model with more correct answers. On a tie, keep the cheaper or faster
one. Set `GROOT_LLM_PROVIDER` to the winner; the other adapter can stay.
