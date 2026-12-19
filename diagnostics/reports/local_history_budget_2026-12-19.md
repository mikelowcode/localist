# Local history budget: first-token cost on gemma4:12b-mlx (2026-12-19)

Script: `diagnostics/diag_local_history_budget.py`. Raw data:
`diagnostics/local_history_budget_2026-12-19.json`. Plan: `PLAN_followups_and_history.md`, Phase A.

**Why.** Local Ollama reported no context size, so `context_profile` budgeted local chat history at its
300-token floor. In the 2026-12-19 DMG test, the previous answer (a 300–425-token headline list) never
reached the prompt, and "Tell me more about the second one" was answered with no history. Before raising
the budget, this measured what history costs the local model.

**Setup.** `gemma4:12b-mlx` on local Ollama, streamed `/api/chat`, `think: false`, `num_predict` 24,
temperature 0, keep_alive 1m. Prompt shaped like a Localist turn: ~1,100-token system message, ~1,000
tokens of other slots, then N tokens of history (Localist's own `len // 4` count) and a question. Three
reps per size.
- *cold*: a nonce at the start of the user message;
- *warm*: the same prompt again with a different final question.

**Result** (median time to first token):

| History (Localist tokens) | Prompt tokens evaluated | Cold | Warm | Added vs 300 |
|---|---|---|---|---|
| 300 | 1,755 | 1.81 s | 1.80 s | — |
| 2,000 | 2,959 | 3.68 s | 3.70 s | +1.9 s |
| 4,000 | 4,383 | 6.08 s | 6.13 s | +4.3 s |
| 8,000 | 7,245 | 10.99 s | 11.99 s | +9.2 s |

**Findings.**
1. History costs about **1 s of first-token time per 1,000 Localist tokens**, roughly linear (≈650 real
   tokens/s prefill, matching the 2026-11-14 hybrid measurement).
2. **No prompt-cache reuse on this model.** `prompt_eval_count` is the full prompt on every call. That
   holds even on the warm repeat, where all but the last line was identical, and for the unchanged system
   message. §3.7e's assumption that local Ollama reuses a cached prefix token by token
   (`prefix_cache_granularity = "token"`) does not hold for `gemma4:12b-mlx`. That's worth its own look;
   it changes no decision here.
3. Localist's `len // 4` overestimates Gemma's tokens by about a third (4,000 Localist ≈ 2,630 real),
   so the ceiling is conservative in real tokens.

**Decision.** Local Ollama history ceiling `LOCALIST_LOCAL_HISTORY_TOKENS`, default **4,000** (+4.3 s at
most, and only when a conversation actually has that much history). With hybrid on, the local tier uses
the token cap: a conversation past the cap moves to cloud, so local history never exceeds it.
