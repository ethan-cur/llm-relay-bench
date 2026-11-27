#!/usr/bin/env python3
"""llm-relay-bench: an open, reproducible probe for LLM API relays and gateways.

Measures what a user of Claude Code / Codex CLI / an OpenAI SDK actually feels
(time to first token, total time, error rate) and collects *signals* about
fidelity (model echo, usage accounting, prompt caching, streaming shape).

Standard library only. The key is read from an environment variable and is
never printed or written to the report.
"""
import argparse, json, os, platform, statistics, sys, time, uuid, http.client, ssl
from datetime import datetime, timezone
from urllib.parse import urlsplit

VERSION = "0.1.0"
UA = f"llm-relay-bench/{VERSION} (+https://github.com/ethan-cur/llm-relay-bench)"
# ~1,300 tokens of fixed, non-secret filler, used for the prompt-caching probe.
CACHE_PREFIX = ("You are a careful assistant. The following reference text is fixed so that "
                "it can be cached by the provider. " + " ".join(
                    f"Reference line {i}: the quick brown fox jumps over the lazy dog, and the "
                    f"checksum of line {i} is {i * 7919 % 10007}." for i in range(80)))


def post(url, headers, body, timeout, stream=False):
    """POST JSON; return dict with status, ttfb_ms, total_ms, text, chunks."""
    u = urlsplit(url)
    conn_cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    kw = {"timeout": timeout}
    if u.scheme == "https":
        kw["context"] = ssl.create_default_context()
    conn = conn_cls(u.netloc, **kw)
    path = u.path + (("?" + u.query) if u.query else "")
    data = json.dumps(body).encode()
    h = {"Content-Type": "application/json", "User-Agent": UA, "Accept": "application/json, text/event-stream"}
    h.update(headers)
    t0 = time.perf_counter()
    out = {"status": None, "ttfb_ms": None, "first_token_ms": None, "total_ms": None, "text": "", "events": []}
    try:
        conn.request("POST", path, body=data, headers=h)
        resp = conn.getresponse()
        out["status"] = resp.status
        out["content_type"] = resp.getheader("Content-Type", "")
        out["ttfb_ms"] = round((time.perf_counter() - t0) * 1000)
        if stream and resp.status == 200 and "event-stream" in out["content_type"]:
            buf = b""
            while True:
                line = resp.readline()
                if not line:
                    break
                line = line.strip()
                if not line.startswith(b"data:"):
                    continue
                payload = line[5:].strip()
                if payload == b"[DONE]":
                    break
                try:
                    ev = json.loads(payload)
                except ValueError:
                    continue
                if out["first_token_ms"] is None and has_text_delta(ev):
                    out["first_token_ms"] = round((time.perf_counter() - t0) * 1000)
                out["events"].append(ev)
        else:
            out["text"] = resp.read().decode("utf-8", "replace")
    except Exception as e:  # network errors are results, not crashes
        out["error"] = f"{type(e).__name__}: {e}"
    finally:
        out["total_ms"] = round((time.perf_counter() - t0) * 1000)
        conn.close()
    return out


def has_text_delta(ev):
    if ev.get("type") == "content_block_delta":  # Anthropic
        return True
    for c in ev.get("choices") or []:  # OpenAI chat
        d = c.get("delta") or {}
        if d.get("content") or d.get("reasoning_content") or d.get("reasoning") or d.get("tool_calls"):
            return True
    return ev.get("type") in ("response.output_text.delta", "response.reasoning_summary_text.delta",
                              "response.reasoning_text.delta")  # OpenAI Responses


def auth_headers(proto, key, mode):
    if proto == "anthropic":
        h = {"anthropic-version": "2023-06-01"}
        h.update({"x-api-key": key} if mode == "x-api-key" else {"Authorization": f"Bearer {key}"})
        return h
    return {"Authorization": f"Bearer {key}"}


def jload(s):
    try:
        return json.loads(s)
    except ValueError:
        return None


def nonce():
    return uuid.uuid4().hex[:8]


# ---------- probes ----------

def probe_latency(a, proto, url, model, headers):
    """N streamed requests with a tiny fixed task; report TTFT / total / errors."""
    rows = []
    for i in range(a.runs):
        msg = f"[{nonce()}] Reply with exactly: pong"
        if proto == "anthropic":
            body = {"model": model, "max_tokens": a.max_tokens, "stream": True,
                    "messages": [{"role": "user", "content": msg}]}
            r = post(url + "/v1/messages", headers, body, a.timeout, stream=True)
        elif proto == "responses":
            body = {"model": model, "input": msg, "max_output_tokens": a.max_tokens, "stream": True}
            r = post(url + "/responses", headers, body, a.timeout, stream=True)
        else:
            body = {"model": model, "max_tokens": a.max_tokens, "stream": True,
                    "messages": [{"role": "user", "content": msg}]}
            r = post(url + "/chat/completions", headers, body, a.timeout, stream=True)
        rows.append({"status": r["status"], "ttft_ms": r["first_token_ms"], "total_ms": r["total_ms"],
                     "error": r.get("error"), "events": len(r["events"])})
        if i < a.runs - 1:
            time.sleep(a.pause)
    ok = [x for x in rows if x["status"] == 200 and x["ttft_ms"] is not None]
    def pct(vals, p):
        vals = sorted(vals)
        return vals[min(len(vals) - 1, int(round(p / 100 * (len(vals) - 1))))] if vals else None
    tt = [x["ttft_ms"] for x in ok]
    tot = [x["total_ms"] for x in ok]
    return {"runs": len(rows), "ok": len(ok), "error_rate": round(1 - len(ok) / len(rows), 3) if rows else None,
            "ttft_ms_median": statistics.median(tt) if tt else None, "ttft_ms_p90": pct(tt, 90),
            "total_ms_median": statistics.median(tot) if tot else None,
            "statuses": sorted({str(x["status"]) for x in rows}), "samples": rows}


def probe_fidelity_anthropic(a, url, model, headers):
    """Model echo, usage fields, and whether a repeated cached prefix is reported as a cache read."""
    res = {}
    sysblock = [{"type": "text", "text": CACHE_PREFIX, "cache_control": {"type": "ephemeral"}}]
    reads = []
    for i in range(2):
        body = {"model": model, "max_tokens": 16, "system": sysblock,
                "messages": [{"role": "user", "content": f"[{nonce()}] Say ok."}]}
        r = post(url + "/v1/messages", headers, body, a.timeout)
        j = jload(r["text"]) or {}
        u = j.get("usage") or {}
        reads.append({"status": r["status"], "model": j.get("model"), "usage": u})
        if i == 0:
            time.sleep(2)
    first, second = reads
    res["model_echo"] = {"requested": model, "returned": first.get("model"),
                         "match": bool(first.get("model")) and str(first.get("model")).startswith(model.split("[")[0])}
    u1, u2 = first["usage"], second["usage"]
    def total_in(u):
        return sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    res["usage_fields_present"] = sorted(u1.keys())
    res["prompt_tokens_total"] = [total_in(u1), total_in(u2)]
    res["prompt_tokens_consistent"] = abs(total_in(u1) - total_in(u2)) <= 3 and total_in(u1) > 0
    res["cache_read_on_second_call"] = int(u2.get("cache_read_input_tokens") or 0)
    res["cache_hit"] = res["cache_read_on_second_call"] > 0
    res["statuses"] = [first["status"], second["status"]]
    res["note"] = ("Count input = input_tokens + cache_creation_input_tokens + cache_read_input_tokens. "
                   "Checking input_tokens alone gives false alarms when caching is active.")
    return res


def probe_fidelity_openai(a, url, model, headers):
    res = {}
    body = {"model": model, "max_tokens": 16, "messages": [{"role": "user", "content": f"[{nonce()}] Say ok."}]}
    r = post(url + "/chat/completions", headers, body, a.timeout)
    j = jload(r["text"]) or {}
    res["status"] = r["status"]
    res["model_echo"] = {"requested": model, "returned": j.get("model"),
                         "match": bool(j.get("model")) and str(j.get("model")).startswith(model)}
    u = j.get("usage") or {}
    res["usage_fields_present"] = sorted(u.keys())
    res["usage_sums"] = (u.get("prompt_tokens", 0) + u.get("completion_tokens", 0) == u.get("total_tokens")) if u else None
    return res


def probe_errors(a, proto, url):
    """A bad key should give a JSON 401/403, not an HTML page or a 200."""
    if proto == "anthropic":
        r = post(url + "/v1/messages", {"x-api-key": "invalid-" + nonce(), "anthropic-version": "2023-06-01"},
                 {"model": "x", "max_tokens": 1, "messages": [{"role": "user", "content": "hi"}]}, a.timeout)
    else:
        r = post(url + ("/responses" if proto == "responses" else "/chat/completions"),
                 {"Authorization": "Bearer invalid-" + nonce()},
                 {"model": "x", "max_tokens": 1, "messages": [{"role": "user", "content": "hi"}]}, a.timeout)
    return {"status": r["status"], "content_type": r.get("content_type"),
            "json": jload(r["text"]) is not None, "pass": r["status"] in (401, 403) and jload(r["text"]) is not None}


def main():
    p = argparse.ArgumentParser(description="Reproducible latency + fidelity probe for LLM API relays.")
    p.add_argument("--anthropic", metavar="BASE", help="Anthropic base (Claude Code ANTHROPIC_BASE_URL), e.g. https://host/api")
    p.add_argument("--openai", metavar="BASE", help="OpenAI base incl. /v1, e.g. https://host/v1")
    p.add_argument("--responses", metavar="BASE", help="Responses base (Codex base_url + /v1 if needed)")
    p.add_argument("--anthropic-model"); p.add_argument("--openai-model"); p.add_argument("--responses-model")
    p.add_argument("--key-env", default="LLM_API_KEY", help="env var holding the key (default LLM_API_KEY)")
    p.add_argument("--auth", choices=["bearer", "x-api-key"], default="bearer", help="Anthropic auth header style")
    p.add_argument("--runs", type=int, default=5); p.add_argument("--pause", type=float, default=6.0)
    p.add_argument("--max-tokens", type=int, default=16); p.add_argument("--timeout", type=float, default=60)
    p.add_argument("--label", default="", help="free-text label for the tester's location/network")
    p.add_argument("--skip-fidelity", action="store_true"); p.add_argument("--skip-errors", action="store_true")
    p.add_argument("--out", help="write the JSON report here (default: stdout)")
    a = p.parse_args()
    key = os.environ.get(a.key_env)
    if not key:
        sys.exit(f"Set {a.key_env} first (the key is read from the environment and never printed).")
    targets = [(n, getattr(a, n).rstrip("/"), getattr(a, n + "_model")) for n in ("anthropic", "openai", "responses") if getattr(a, n)]
    if not targets:
        p.error("pass at least one of --anthropic / --openai / --responses")
    report = {"tool": "llm-relay-bench", "version": VERSION, "time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "tester_label": a.label, "python": platform.python_version(), "runs": a.runs, "results": []}
    for proto, base, model in targets:
        if not model:
            sys.exit(f"--{proto}-model is required for --{proto}")
        h = auth_headers("anthropic" if proto == "anthropic" else "openai", key, a.auth)
        item = {"protocol": proto, "base": base, "model": model,
                "latency": probe_latency(a, proto, base, model, h)}
        if not a.skip_fidelity:
            if proto == "anthropic":
                item["fidelity"] = probe_fidelity_anthropic(a, base, model, h)
            elif proto == "openai":
                item["fidelity"] = probe_fidelity_openai(a, base, model, h)
        if not a.skip_errors:
            item["bad_key"] = probe_errors(a, proto, base)
        report["results"].append(item)
        L = item["latency"]
        print(f"{proto:9} {model:24} ok {L['ok']}/{L['runs']}  TTFT median {L['ttft_ms_median']} ms  p90 {L['ttft_ms_p90']} ms", file=sys.stderr)
    s = json.dumps(report, indent=2, ensure_ascii=False)
    if key in s:  # belt and braces
        s = s.replace(key, "***")
    if a.out:
        open(a.out, "w").write(s + "\n")
    else:
        print(s)


if __name__ == "__main__":
    main()
