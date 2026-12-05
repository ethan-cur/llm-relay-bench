# llm-relay-bench

**An open, reproducible way to measure an LLM API relay or gateway: time to first token, error rate, prompt caching and usage accounting, for Claude Code, Codex CLI and OpenAI-compatible clients.**

One Python 3 file, standard library only. Run it yourself, from your own network, against any relay (including ours). Results are JSON so they can be diffed, plotted or published as open data.

> Why: "fast" and "stable" are the two words every API relay uses, and almost none publish a method you can rerun. This repo is that method. It does not rank anyone; it gives you the numbers from where you sit.

## What it measures

| Probe | What it sends | What it reports |
|---|---|---|
| Latency (`--runs N`) | N tiny **streamed** requests (`"Reply with exactly: pong"`, `max_tokens` 16), each with a random nonce so nothing is served from a response cache | status per run, error rate, **TTFT** median and p90, total time median |
| Fidelity, Anthropic | Same ~1,300-token system prefix with `cache_control` twice | `model` echoed back, usage fields present, whether total prompt tokens match across calls, whether the 2nd call reports `cache_read_input_tokens` |
| Fidelity, OpenAI | One chat completion | `model` echoed back, `prompt + completion == total` |
| Bad key | Request with an invalid key | Expect a **JSON 401/403**, not a 200 or an HTML page |

Protocols: Anthropic Messages (`/v1/messages`, what Claude Code uses), OpenAI Chat Completions, and OpenAI Responses (what Codex CLI uses with `wire_api = "responses"`).

## Usage

```bash
curl -fsSLO https://raw.githubusercontent.com/ethan-cur/llm-relay-bench/main/relay_bench.py
export LLM_API_KEY=...            # read from the environment, never printed or saved

# Claude Code style endpoint (ANTHROPIC_BASE_URL)
python3 relay_bench.py --anthropic https://relay.example.com --anthropic-model <claude-model-id>

# OpenAI-compatible + Codex Responses
python3 relay_bench.py --openai https://relay.example.com/v1 --openai-model <model-id> \
                       --responses https://relay.example.com/v1 --responses-model <model-id>

# 10 runs, a label for where you are, JSON to a file
python3 relay_bench.py --anthropic https://relay.example.com --anthropic-model <id> \
                       --runs 10 --label "Shanghai, home fiber" --out result.json
```

Options: `--auth x-api-key` (Anthropic header style), `--pause` seconds between runs (default 6, to stay under typical 10 req/min limits), `--skip-fidelity`, `--skip-errors`, `--key-env MY_VAR`.

## Method (so results are comparable)

1. **Same task everywhere**: a fixed 1-line prompt, 16 output tokens, streaming on. TTFT = time from sending the request to the first text, reasoning or tool delta.
2. **No cache cheating**: every latency prompt carries a random nonce.
3. **Report the median and p90, never the best run.** Report error rate next to latency; a fast relay that fails 1 in 5 requests is not fast.
4. **State where you tested from** (`--label`): city, ISP, wired or Wi-Fi. Latency to a relay is mostly geography.
5. **Publish the raw JSON**, not just a chart. The report contains no key.
6. **Fidelity results are signals, not proof.** A matching `model` field and working prompt caching are consistent with a genuine upstream model; they cannot prove it. Anyone who claims a single test "proves" model authenticity is overselling.

### A common false alarm: usage with prompt caching

With Anthropic prompt caching, `input_tokens` only counts the **uncached** part. The real prompt size is `input_tokens + cache_creation_input_tokens + cache_read_input_tokens`. Self-consistency checks that read `input_tokens` alone will flag honest providers. This tool sums all three.

## Contributing results

Open a pull request adding your JSON under `results/YYYY-MM-DD/<relay>-<label>.json`. Please don't edit other people's files, and say if you work for the relay you tested.

## Related

- [llm-endpoint-check](https://github.com/ethan-cur/llm-endpoint-check): one-shot "why does my Base URL return 404/401/HTML" diagnosis.
- [claude-code-config-generator](https://ethan-cur.github.io/claude-code-config-generator/): generate Claude Code / Codex CLI config for any endpoint.
- [claude-code-custom-base-url](https://ethan-cur.github.io/claude-code-custom-base-url/): setup guide and troubleshooting table in 5 languages.
- [Setup cheat sheet in 11 languages](https://ethan-cur.github.io/claude-code-custom-base-url/guides/) (Claude Code, Codex CLI, Antigravity CLI, OpenCode; EN / 中文 / Türkçe / Tiếng Việt / 日本語 / Deutsch / Español / Indonesia / Русский / Português / 한국어), plus [Gemini](https://ethan-cur.github.io/claude-code-custom-base-url/gemini/), [OpenCode](https://ethan-cur.github.io/claude-code-custom-base-url/opencode/) and [Codex](https://ethan-cur.github.io/claude-code-custom-base-url/codex/) pages.

## Disclosure

Maintained by the team that operates [qcode.cc](https://qcode.cc), an API relay for Claude Code and Codex CLI. We wrote this so people can check relays (ours included) themselves. It is vendor-neutral and has no built-in list of providers. Contact: hi@qcode.cc

## License

MIT
