# Engines: translation, transcription and dubbing

How the engine code fits together and the rules it follows. Verified against
the code on `baihe-subtitler`; module and function names are cited instead of
line numbers so the page survives edits. Measured ASR results live in
`asr-experiments.md`, not here.

## 1. Translation engines

### The package

Callers import the `engine_backends` module that defines a name
(`from engine_backends import shared`). The package is split by provider and role
(its `__init__.py` docstring has the same list):

| Module | Holds |
|---|---|
| `pricing.py` | `CLAUDE_MODELS`, `GEMINI_MODELS`, `OPENAI_MODELS`, `PRICING_PER_MILLION_TOKENS`, `estimate_cost*`, `resolve_cost_cap` |
| `shared.py` | usage totals, `call_with_backoff`, id-keyed request and parsing, moderation detection (re-exports `redact_secrets`) |
| `redaction.py` | `redact_secrets` and its `_SECRET_PATTERNS`, `redact_sent_credentials` |
| `prompts.py` | prompt builders shared by the LLM engines |
| `claude.py` | `ClaudeEngine` (Anthropic SDK) |
| `openai_compat.py` | `DeepSeekEngine` (OpenAI SDK pointed at `api.deepseek.com`), `OpenAIEngine` (call through `lib.http` to Chat Completions), `OpenAICompatibleEngine` (the same call to the server saved in Settings) |
| `compatible_server.py` | that server: its address, key and model, whether it is free, its model list, and what its errors may say |
| `gemini.py` | `GeminiEngine` (call through `lib.http` to `generateContent`), free-tier pacing and rate status |
| `local.py` | `OllamaEngine` (REST to a local server, or ollama.com with a member's own key for a cloud tag), `check_ollama_reachable` |
| `llm_tasks.py` | `call_llm_json` and the single-prompt helpers (speaker tagging, pacing rewrite, consistency check, episode summary, flagging) |
| `engine_registry.py` | `ENGINES`, capability tags, notes, model overrides, `get_engine` |
| `fallback.py` | `FallbackEngine`, the translate fallback chain |
| `standalone.py` | the standalone (non-drama) text translator |
| `translate_pipeline.py` | Reflect mode and the per-run translate loop (`translate_lines_with_engine`) |
| `translate_reply_repair.py` | Re-asks empty lines, the merge/shift guard and the novel script-leak check; a mixin of `_TranslateRun` |
| `flag_reasons.py` | flag keys a line can carry and their labels |
| `reflect_prompts.py` | the three Reflect-mode prompts (per-batch text, and instructions + text as one string for bulk) |
| `translation_guard.py` | post-checks for replies that carry every id but are merged, shifted or untranslated, and the bounded re-ask of just those lines |

Engine map today:

| Engine id | Class | Transport | Needs |
|---|---|---|---|
| `claude` | `ClaudeEngine` | `anthropic` SDK | key |
| `deepseek` | `DeepSeekEngine` | `openai` SDK | key |
| `openai` | `OpenAIEngine` | `lib.http` | key |
| `openai_compatible` | `OpenAICompatibleEngine` | `lib.http` to the saved address | an address and a model; a key only if the server asks for one |
| `gemini` | `GeminiEngine` | `lib.http` | key (free-tier keys are paced client-side) |
| `ollama` | `OllamaEngine` | `requests` to the local server | none; a running Ollama |

The `deepseek` engine needs the `openai` package, which is why
`diagnostics.OPTIONAL_DEPENDENCIES["openai"]` is described as "DeepSeek
translation engine".

**Echo (testing)** (`echo`, `engine_backends/echo.py`) is the one test engine in the
app: no model, no key, output `[EN] <text>`. Developer Mode only: it is added to
`ENGINES`, `FREE_ENGINES` and `KEYLESS_ENGINES` when the setting is saved on (and at
server start) and removed when it is saved off, so a run naming it then gets the
usual refusal with a Developer Mode hint. Bulk translate needs a batch provider
(Claude, Gemini), so it does not accept Echo.

**No other real engines exist.** DeepL, Google Cloud Translation and LibreTranslate
were removed. `engine_registry.REMOVED_ENGINES` keeps their ids so a saved
preset, routing rule or fallback chain that still names one is refused with
`unknown_engine_message()` ("The X engine was removed") instead of a bare
KeyError. The only trace left is a DeepL key pattern in
`redaction._SECRET_PATTERNS`, which is harmless. The key-free `FakeEngine` lives in `tests/fake_engine.py`
(id `fake`, output `[TEST] <text>`), is `EchoEngine` with a different prefix, is installed by `tests/conftest.py` and by
`frontend/e2e/serve_seeded_api.py`, and is never in the shipped `ENGINES`.

### The OpenAI-compatible engine

One server of the PC owner's choice with OpenAI's Chat Completions API. The rules that differ from the other
engines, and why:

- **Address and key go together.** `compatible_server.saved_server` reads them in one go, both from `.env`
  (`BAIHE_OPENAI_COMPATIBLE_URL`, `_KEY`) or both from the PC's environment, never one from each. Saving an
  address with another scheme, host or port, or clearing it, removes the key in the same rewrite
  (`settings_service._move_compatible_server`). So a key never reaches a server it wasn't typed for, and the
  engine ignores the `api_key` it is handed for the same reason.
- **Home or public is judged from the text** (`url_guard.is_home_server`): `localhost` or a private IP address
  is home, any other name is public whatever it resolves to, and link-local, multicast and reserved addresses
  are refused. A public server is checked and pinned on every request (`http.check_public`), so its name can't
  come to mean a machine on the home network. Redirects and system proxies are never used.
- **Free or paid follows from that** (`compatible_server.runs_free`), so ask `engine_registry.is_free_engine`,
  never `name in FREE_ENGINES`. A home Ollama serving a `-cloud` tag through its compatible endpoint is paid.
  A home proxy that forwards to a paid service can't be told apart; the card says so.
- **The price is not known** on a public server (`engine_registry.price_unknown`, `pricing.UNPRICED_ENGINES`).
  An estimate is then `None` with `price_unknown: true`, never 0, which the UI shows as "free"; Benchmark Lab's
  totals stay numbers with the flag beside them. A finished call is logged with its tokens and no cost (NULL),
  and every spend figure carries the count it leaves out (`unpriced_calls`). No cap can hold such a run back, so
  unattended work refuses it (`paid_job_service.refuse_unknown_price`) and a Library batch skips those titles.
  A run a person starts goes ahead, as on any paid engine with no cap set, also when its steps pass through the
  queue (`page_run_service.start_step`: only the chain after an import is unattended).
- **Who may use it is checked twice**: in `require_engines_allowed`, and again in `get_engine`, because a home
  server can become a public one while a run waits. An account needs `engines.paid` (`paid_limits.may_use_paid`)
  and no monthly limit of its own (`beyond_own_limit`), which could never fill up.
- **One model**, the one saved in Settings (`openai_compatible_model`). A request naming another is refused:
  with no prices to go by, only the owner chooses what a run costs. Saved choices (a profile, a title's last run,
  a followed channel) therefore keep no copy of the name (`engine_registry.model_to_save`), which would be
  refused after the next change. A restored backup keeps this PC's model.
- **Its errors and refusals can say anything**, and both are stored where a member can read them, so
  `compatible_server.quoted` takes out the key that was sent, by value (`redact_sent_credentials`), addresses
  (URLs, IP addresses, `name:port`, `host='name'`) and file paths.
- Replies go through `shared.request_checked_translations`, as Ollama's do: a small model may answer in Chinese
  or be cut off. A reasoning model's thoughts are dropped first, also when only their closing tag arrives.

### What `shared.py` provides

- **Id-keyed requests.** `request_translations_with_retry(zh_lines,
  speaker_names, call_model_fn, ..., engine_name=)` is the one loop
  behind every engine's `translate_batch`. It numbers lines
  (`build_numbered_lines`), asks the model for a JSON object `{"<id>": "<text>"}`,
  and re-requests only the ids that came back missing (`max_retries`, default
  1). Ids are `1..n` for that one call, never the lines' database ids (a
  model copying long near-identical ids slips a digit or skips one). Key k
  is the k-th line passed in; the reply is still read by key, never by its
  order. A line still missing after the retry stays blank; it never borrows
  another line's text.
- **`parse_id_keyed_json(text, expected_ids)`.** Returns `{id: text}` for ids
  that came back as strings. A bare JSON array is treated as malformed (`{}`)
  because positional matching is exactly the bug this exists to prevent.
  `extract_first_json_value` tolerates prose around the JSON (small local
  models add it).
- **`_id_keyed_batch_request`.** The same loop with a caller-built prompt, used
  by Reflect mode's three passes (`reflect_translate_batch`) and `llm_tasks`.
- **`call_with_backoff(fn, max_retries=5, ...)`.** Rate-limit errors
  (`_is_rate_limit_error`: status 429, 503 or 529, a `RateLimit` class name, or "429" in
  the text when no status was given) back off exponentially; any other error
  gets one quick retry, then raises. Sleeps go through `_cancellable_sleep`, so
  a cancelled job stops waiting (`TranslationCancelled`). These are re-raised
  at once, never retried: `TranslationCancelled`, `FreeTierDailyLimitReached`,
  `HeadroomError`, `LLMTaskTimeout` and `ProviderResponseTooLarge` (the reply
  was already billed), and a rate-limit error from a fallback chain that has
  tried every engine.
- **`redact_secrets(text)`, `redact_for_storage`, `safe_url`,
  `strip_url_queries`.** Pattern-based scrubbing of keys (`sk-`, `AIza`,
  `key=`, `Authorization`/`Bearer`, DeepL, URL userinfo) from any error text.
- **Moderation.** `ContentModerationBlocked(engine, reason)` is raised from each
  engine's own `translate_batch` on a structural signal (Claude
  `stop_reason == "refusal"`, OpenAI-style `refusal`/`content_filter`, Gemini
  `blockReason`/`SAFETY`). `_detect_soft_refusal_text` is a lower-confidence
  fallback used only when a non-empty reply parsed to zero ids.
- **`SDK_REQUEST_TIMEOUT` (300 s).** Per-request timeout for the Anthropic and
  OpenAI clients and the OpenAI REST call; non-streaming replies send nothing
  until complete, so a shorter bound would re-bill a reply still in flight.

### Reply guard and Reflect's cached instructions

- **`translation_guard.py`** runs after each batch in `translate_pipeline` (not in Reflect mode or sentence groups, and not for an engine with `checks_replies = False`, which Echo sets). It is on by default only for non-Claude and non-Gemini-Pro engines: `engine_registry.default_reply_guard` (next to `default_batch_size`, same classification) turns it off for any Claude model and the Gemini Pro class, which showed no real mix-ups in 2,700 measured replies. Weaker engines, Flash/Flash-Lite, Ollama and unknown models keep it. The setting `translate_reply_guard` (Settings > Translation > Translation style: Auto / On / Off, default Auto) is read through `settings_service.reply_guard_override()` and passed as `check_replies` (None for Auto) by the Workspace job, the off-peak bulk run (stored in the job args at submit) and the CLI, so root modules never read settings. A `check_replies` argument passed by a caller still overrides the pipeline default; On cannot make an engine with `checks_replies = False` check. `guard_batch` picks replies that carry every id but look merged (far too long for the source), shifted (far too short, or a pair that fits better swapped), duplicated, or still in source script outside quotes and glossary terms. It re-asks only those lines, in chunks of at most half the batch (so at most two extra requests per batch), keeps a re-ask only if it fails fewer checks, and never loops. Lines still suspect get flag `uncertain_translation` with the note "check: may be merged or shifted" when they had no flag. A stop (cancel, cost cap, an earlier failure) ends the re-asks; daily-limit, headroom and timeout errors also reach the job's `errors`.
- **Reflect** (`reflect_translate_batch`) sends its stable instructions as the system block (cached on Claude) on all three passes, so `usage_cb` takes `(input, output, cache_read, cache_write)`. `passes=1` (internal, no setting) stops after the faithfulness draft.

### Response size caps

Provider calls go through `engine_backends.shared.post_json`, which POSTs via
`lib.http` and reads the body through `lib/capped_body.read_capped` (default
16 MB, `PROVIDER_RESPONSE_MAX_BYTES`, plus a total deadline). It raises
`ProviderResponseTooLarge` with no URL or header in the message; a non-2xx
status raises `requests.HTTPError`. Only Ollama's streamed call
(`engine_backends/local.py`) uses `stream=True` with `read_json_capped`. The
Anthropic and OpenAI SDK clients are bounded by `SDK_REQUEST_TIMEOUT` only. A
new engine should call `post_json` rather than `requests` and `resp.json()`.

### Engine ids, lists and what the UI sees

- `engine_registry.ENGINES` is the one list; every picker is built from it
  (`services/translate_service.list_engines` adds label, `free`, models,
  `key_configured`). The Settings key list is the one place this is copied by
  hand: `ENV_NAMES` in `services/settings_service.py` against `SECRET_ENGINES`
  in `frontend/src/pages/settingsKeys.ts`, and `tests/test_engine_key_lists.py`
  fails if they drift.
- **Free vs paid.** `is_free_engine(name)` is the one question to ask.
  `FREE_ENGINES` is empty: Ollama runs hosted tags only and
  they are billed per token (`pricing.py`), so cost, cap, queue and auto-start
  treat it as paid; the OpenAI-compatible engine is free or paid by its saved
  server. `engine_registry.open_to_all_accounts` is the separate
  access question: Ollama stays open to accounts without `engines.paid` for
  the tags in `local.MEMBER_CLOUD_MODELS` (owner decision 2026-11-24).
  Gemini is not in it because free or paid depends on the key; the per-run
  "Gemini free tier" setting decides, and `engine_picker_label` swaps in
  `GEMINI_FREE_TIER_NOTE`. `KEYLESS_ENGINES` (the same one) skips key checks.
- **Picker notes.** `ENGINE_NOTES` and `GEMINI_FREE_TIER_NOTE` are one short
  sentence each (at most 80 characters, pinned by a test, and short enough to stay readable in the narrow closed select) because the closed
  engine `<select>` shows them whole. Detail that used to sit in them:
  - Claude: model names are left out of the note; defaults are Sonnet 5.5 and Opus 5.5 (`CLAUDE_MODELS`); supports
    novel reference and prompt caching.
  - DeepSeek: roughly 5-10 cents per drama on V4 Flash; prompt caching makes
    the repeated glossary/style block nearly free; OpenAI-compatible API.
  - Gemini: close to DeepSeek pricing on Flash-Lite. Google renames and
    reprices often, so check `GEMINI_MODELS` if a run starts failing.
  - OpenAI: Chat Completions API, key from platform.openai.com; check
    `OPENAI_MODELS` if a run starts failing.
  - Ollama: runs `OLLAMA_MODELS` (Gemma 4) on your own GPU; free, private and
    unlimited. See the model sizes in `OLLAMA_MODELS` for what fits a 12 GB card.
    The `OLLAMA_CLOUD_MODELS` tag (`gemma4:31b-cloud`) is Ollama's hosted
    model, reached through the same local server after `ollama signin` (the owner's
    account): the subtitle text is processed on Ollama's servers and billed per token
    (priced in `PRICING_PER_MILLION_TOKENS`, so the spend caps count it; the retired `gemma4:cloud` tag stays priced there for settings that still name it).
    A hosted tag with no price row is costed at the dearest priced cloud rate, never $0.
    The engine serves only hosted tags (`require_hosted_model` refuses any other, so a saved local tag stops with a plain message), so it never takes the GPU queue slot or the memory checks, and a 429 becomes `OllamaCloudLimitError`, which the normal
    backoff retries. A signed-in member who saved their own Ollama key has their cloud calls
    sent to `https://ollama.com/api/chat` instead, with `Authorization: Bearer <key>`, no
    redirects, and the tag without its cloud suffix (`direct_cloud_model`); the key comes from
    `member_cloud_key` (the request's member, or the key a job carried from its start through
    `carry_member_cloud_key`, so removing it mid-run never moves the run onto the owner's
    account). A member without a key still uses the PC's sign-in. Any tag
    ending `-cloud` or `:cloud` counts as hosted (`is_ollama_cloud_model`); the engine list
    flags those. They are kept out of `ENGINE_MODEL_DICTS["ollama"]`, refused as a Diagnostics
    default replacement, and ignored on read if a restored backup carries one as the default
    (`model_override_for_default`). A household user needs `engines.paid`, or their own saved
    Ollama key, to use one outside `MEMBER_CLOUD_MODELS` (gemma4:31b-cloud, open to every
    account since 2026-11-24): every
    route that takes a client-chosen `model` passes it to `require_engines_allowed(request,
    engine, model=...)` (or calls `require_cloud_model_allowed`), and a sweep test fails any
    such route that doesn't. Routes that need `engines.paid` or are PC-only, and the
    estimate / Ollama-check routes that never send text, are the listed exceptions.
  - Gemini free tier (`GEMINI_FREE_TIER_LIMITS`): Flash 10 requests/min and
    250/day; Flash-Lite 15/min and 1000/day; 250,000 tokens/min shared across
    models. Pro isn't available. The free-tier note drops these numbers. Google may use the text to improve its
    products, and people may read it.
  Callers without `engines.paid` are limited to `open_to_all_accounts` engines
  (`translate_run_service`, `discover_lookup_service`).
- **Capabilities.** `ENGINE_CAPABILITIES` tags (`translate`, `instructions`,
  `long_context`, `local`, `cheap`, `grounded_search`) feed
  `services/engine_routing_service`, which resolves a task such as "episode
  summary" to an engine. Nothing switches engine on its own.
- **"Can't do this" messages.** `TRANSLATION_ONLY_ENGINES` (empty now) names engines with no
  instruction following. Services that need it refuse with
  "`<engine>` is a translation-only engine and can't do this." (see
  `line_ai_service`, `reader_service`, `resegmentation_service`,
  `review_extras_service`); Reflect is refused with "`<engine>` can't run
  Reflect mode." (`translate_run_service`). Line helpers fall back to the
  `llm.instructions` capability engine. Bulk mode refuses anything but
  Claude, paid Gemini or DeepSeek; bulk Reflect refuses DeepSeek.
- **Model choice.** Built-in defaults come from each constructor's `model`
  default (`builtin_default_model`). A user override
  (`model_overrides.defaults` / `.tiers` app settings, written only from
  Diagnostics) wins via `effective_default_model`; `WORKFLOW_TIERS` (draft,
  standard, release) are fixed starting points. `OpenAIEngine` additionally
  refuses any model that is not in `OPENAI_MODELS` (the retired GPT-5 ids run as the default) or on OpenAI's own listed
  GPT-6+ extras, because an unpriced model would slip past the cost caps.

### Pictures

`engine_backends/vision.py` (`read_image_text`, ) sends one picture and a fixed "copy the text, do not translate" prompt to Claude, Gemini, OpenAI or Ollama, each in its own image shape (Claude image block, Gemini `inlineData`, OpenAI `image_url` data URL, Ollama `images`), and returns the text plus the provider's token counts. DeepSeek is refused. OpenAI's request carries `max_completion_tokens` and a low `reasoning_effort`. A request logs its own usage from its worker thread (`on_done`), so a call the deadline abandons is still billed in the log. `services/image_text_service.py` owns the limits, the worst-case price estimate and the cap check; the route is `POST /api/translate/read-image` (engines.paid, from any device).

### Cost caps and bulk batches

- `pricing.estimate_translation_cost` is shown before a run starts. `resolve_cost_cap(job_cap,
  monthly_cap, month_spend)` returns the tighter of the per-job cap and what is
  left of the monthly cap, or a refusal when the month is already spent.
- A cap applies only to `translate_run_service._CAP_ENGINES` (`claude`,
  `deepseek`, `gemini`, `openai`, `openai_compatible`, `ollama`) and not to free-tier Gemini
  or an OpenAI-compatible server at home
  (`engine_cap_applies`). With a `FallbackEngine`, each engine has its own cap
  and spend.
- `bulk/bulk_translate.py` submits whole-drama batches (`bulk/bulk_apply.py` applies the results,
  `bulk/bulk_reflect.py` is the Reflect pipeline, `bulk/bulk_poll.py` polls, resumes and cancels): Claude Message Batches and
  Gemini Batch API at `BATCH_PRICE_FACTOR = 0.5`, and DeepSeek scheduled into
  its off-peak window (no batch API). Results are applied by line id, and only
  to a line that still exists, whose source hash is unchanged and whose English
  was not edited in the meantime.
- `FallbackEngine` (max `MAX_FALLBACK_ENGINES = 2` extras) wraps engines of the
  same class (all instruction-following, or all translation-only). It retries
  transient errors, switches on auth or connection failures for the rest of the
  run, and records each switch in `events`.

### Arguments of the translate pipeline

What each argument of `translate_lines_with_engine` (`engine_backends/translate_pipeline.py`) does; `_TranslateRun` reads them from one namespace.

stop_before_batch: checked only between batches, never during a request:
a batch already sent is finished and kept (cancel_check_cb is the one that
abandons a request in flight).

parallel_chapters: 2 or 3 translates that many novel chapters, or parts of a
whole-title subtitle run cut at pauses of SCENE_LANE_GAP_SECONDS or more, at once (setting
`novel_parallel_chapters`, Settings > Translation style, default 3), read through
`settings_service.parallel_chapters()`. Only Claude, GPT, DeepSeek, a paid Gemini key and an Ollama `-cloud` model qualify
(`can_run_in_parallel`); each lane gets its own engine copy, batches inside a chapter stay in
order. Under a job or monthly cap a batch starts only while the ones in flight (each costed as the
dearest batch so far, or from the pre-run estimate before one is measured) leave room, and the first batch goes alone, so the cap is passed by about one
batch as in a one-chapter run (more only if a later batch costs more than any before it) (`_reserve_batch`; the monthly room comes from `month_cap_left_cb`).
Each lane has its own rate-limit wait budget. In this mode every chapter start cuts a batch (`one_chapter_per_batch`), because a chapter start in the first half of a batch otherwise leaves chapters sharing a request and the lanes find fewer chapters than the book has (6 chapters gave 3 lanes' worth of groups).

reasoning: "less" (the saved choice `claude_reasoning` / `openai_reasoning`, read through
`settings_service.reasoning_override(engine_name)`) sends `thinking: {"type": "between_tools"}` to
claude-sonnet-5-5 (it refuses "disabled") and `reasoning_effort: "low"` to gpt-6-luna
(`engine_backends/thinking.py`); every other model ignores it. Only the Workspace translate job and
the bulk submit pass it, so Compare, the stronger-engine retry and Live keep the provider default.
scene_aware_batches: start batches at scene breaks (plan_batches)
instead of cutting fixed slices of batch_size. Same maximum size.
scene_break_gap: the pause, in seconds, that counts as a scene break.
sentence_limits: how much translate_by_sentence may join into one sentence.

translate_by_sentence: show the model each run of timed fragments that
makes one sentence as that whole sentence, and put its English back onto
the fragments (translate.sentence_groups). None means the title's saved choice
(drama_meta["translate_by_sentence"]), so every translate path agrees.
Inert for Reflect mode and for engines that don't follow instructions.
sentence_groups_cb: optional callable given the line ids of each sentence
of two or more parts, once, when the run groups them.
glossary_reask_cb: optional callable given how many lines a batch's glossary check
asked the engine to redo (not called when none were).

replace_flags: flag keys the redo of those flagged lines replaces. A line
carrying one of them has the flag cleared the moment its new English lands
(a flag the run then sets on the new English stands). Every other flag is left
alone, as a plain retranslate does.

check_replies: run the merged/shifted-reply guard. None = the engine
and model's default (default_reply_guard); an explicit True/False wins.
An engine with checks_replies = False is never checked.

detail_cb: optional callable (fraction, message) for a job that wants
finer progress than progress_cb: fires at the start and end of every
batch, after each Reflect pass starts, and while a retry waits. When
given it replaces progress_cb entirely, so a caller passes one or the
other. The fraction never decreases and never exceeds 1.0.

cancel_check_cb: optional callable returning True if the run should
stop cooperatively between batches -- e.g. background_jobs.is_cancel_requested,
so a background translation job can be stopped safely (rather than
racing a destructive action like a full library reset against a
thread that's still writing).

reflect: "High quality" mode -- runs reflect_translate_batch
(three passes: faithfulness, reflection, expressiveness) per batch
instead of engine.translate_batch's single pass. notes_cb, if given,
is called once per batch with a list of {line_idx, term, note_type,
note} dicts (translate.translation_guide's translation-notes shape) for
whichever lines the reflection pass actually critiqued -- call
db.save_translation_notes(...) from it. Ignored when reflect=False.

ollama_num_ctx_override: optional Settings override for OllamaEngine's
context-window size. Ignored by every other engine. OllamaEngine
itself never lets this go below what the actual prompt needs --
see _estimate_ollama_num_ctx's docstring for why.

lines: list of objects with .zh and .en attributes (mutated in place).

character_names: optional {speaker_label: character_name} (see
db.list_characters) -- resolves each line's raw diarization label
into an actual name shown to the translator, e.g. "[Xiaoling] 你好"
instead of just "你好". Drives correct pronouns/honorifics/register,
which the model previously had zero signal for. A line whose speaker
has no name set is shown with no prefix at all, not the raw label
(a diarization id like "SPEAKER_00" isn't a name and would just be
noise for the model to ignore).

save_cb: optional callback invoked after every batch (successful or
not) with the full `lines` list so far, so progress survives a
crash/network failure partway through -- call db.save_lines(...)
from it. Without this, a failure on batch N loses batches 1..N-1
too if the caller only saves once at the very end.

usage_cb: optional callback invoked after every successful batch
with (input_tokens, output_tokens, cache_read_tokens,
cache_write_tokens) -- call db.log_usage(...) from it for cost
tracking. input_tokens is the whole prompt; the cache counts are the
parts of it read from / written to a provider prompt cache. In
Reflect mode it's called once per LLM pass with just (input_tokens,
output_tokens), so give the last two parameters defaults. Only fires
for engines that report usage; pure-MT engines don't report token
counts the same way, so nothing is logged for those.

cost_cap_usd: stop cleanly once this run's estimated spend
(estimate_cost_for_engine over each batch's real reported usage)
reaches this many dollars. Checked after each batch, so the batch
that crosses the cap still finishes and is saved -- the run can go
over by at most one batch, and never loses finished work. cap_cb, if
given, is called with the amount spent when the cap stops a run that
still had batches left.

target_ids: optional set of permanent line ids -- only those lines are
translated (on top of the force_retranslate rule); every other line
still serves as look-back/look-ahead context.

keep_checked: with force_retranslate, a line marked Checked that has
English is left alone; it still serves as context.

A failed batch is retried once, then, if it fails again, its lines
are left untranslated (.en stays empty) and noted in the returned
`errors` list, rather than raising and losing everything after it.
A batch whose engine returns the WRONG NUMBER of translations is
treated the same way -- a real, confirmed bug this replaces: the
old code paired the response with the batch by raw list position
(zip()), so a response one line short (a common LLM failure: merging
two lines into one, or silently dropping a line) silently shifted
every translation after the gap onto the wrong line. A length
mismatch is now always a batch error, never a misassignment --
fixing the actual mismatch (an engine's own id-keyed JSON response
parsing, for Claude/DeepSeek/Gemini/Ollama) lives in each engine's
own translate_batch, since that's where the real per-line recovery
(retry only the missing ones, not the whole batch) can happen with
the id information still available; by the time a bare list[str]
reaches here, all this can safely check is its length.

By default, lines that already have non-empty .en are skipped --
so calling this again after a partial failure only retries what's
actually missing, instead of re-translating (and re-paying for)
everything. Pass force_retranslate=True to redo everything anyway.

context_window: how many already-translated lines immediately before
each batch get shown to the model (as "how this was already
translated", not something to retranslate). Batches are translated in
isolation otherwise -- a pronoun or a person referred to only by
relation ("her", "that guy") a few lines back has nothing to resolve
against, and the model has to guess fresh every batch instead of
staying consistent with what came right before it. 0 disables this.

context_window_ahead: same idea, forward instead of back -- how many
lines immediately AFTER this batch (raw, untranslated) get shown for
context only. A line ending on a cliffhanger or an incomplete thought
previously had nothing to resolve against going forward, only
backward. 0 disables this.

## 2. Rules learned from bugs

1. **Match results by id, never by position.** Use
   `request_translations_with_retry` / `parse_id_keyed_json`. A short or
   reordered model reply once shifted every later translation onto the wrong
   line.
2. **Keys go in headers.** Gemini sends `x-goog-api-key`, OpenAI and Groq send
   `Authorization: Bearer`, the SDKs take the key in the client. Never put a
   key in a URL, log line or stored error. Wrap any provider error text in
   `redact_secrets` (or `redact_for_storage` for something saved) before it is
   shown, stored or logged. API responses carry booleans for "key set", not the
   key, a path or a fetched URL.
3. **Every outbound call has `timeout=`.** `tests/test_static_analysis.py`
   enforces it for everything under `engine_backends/`,
   `services/`, `api/` and a list of other modules; a new HTTP-calling module
   outside those goes on that list. Bodies of unknown size are read with
   `post_json` (see above).
4. **Patch the module that uses a name.** A test patches
   `engine_backends.llm_tasks.call_llm_json`, `engine_backends.local._ollama_reachability_cache`,
   and so on. A caller that did `from engine_backends.x import name` holds its own
   copy, so patch it in the caller's namespace.
5. **Moderation is its own error.** Raise `ContentModerationBlocked` from the
   structural signal in `translate_batch` instead of returning empty text, so
   the caller can flag the line with the provider's real reason.
6. **Ollama context.** `estimate_ollama_num_ctx` sizes `num_ctx` per request
   (floor `OLLAMA_MIN_NUM_CTX = 16384`) because an undersized window truncates
   the prompt from the start, silently dropping instructions and glossary.
7. **Ollama models and reasoning.** `OLLAMA_DEFAULT_MODEL` is the hosted `gemma4:31b-cloud`; `OLLAMA_MODELS`
   is empty, and `REMOVED_LOCAL_MODELS` (TranslateGemma 27B and 12B)
   resolve to the default through `engine_registry.drop_removed_model`; the API accepts a hosted tag typed by hand
   and refuses a local one. When nothing picked an engine, `translate_service.default_hosted_engine` uses
   Ollama's hosted Gemma, or OpenAI (GPT-6 Luna) when Ollama does not answer and an OpenAI key is saved.
   `<think>` blocks in a reply are stripped before parsing; a separate
   `thinking` field is never read.
8. **Thinking on translation runs.** Off for every run (Workspace, bulk):
   `build_translation_context` sets `reply_without_thinking`, so DeepSeek gets
   `thinking: disabled` and Ollama `think: false` (`engine_backends/thinking.py`,
   shared with Live). Engines without a request switch (Claude, Gemini, OpenAI,
   the translation-only engines) are unchanged, and so are Reflect's passes and
   a Claude/Gemini batch. Comics are not covered: Scanlate calls `call_llm_json`,
   which has no switch. The removed "Think harder" option left a `thinking`
   field that run requests still accept and ignore, a `dramas.translate_thinking`
   column nothing reads, and a `thinking` key in older off-peak jobs'
   `translate_args`, also ignored. Reasoning is never saved: `<think>` blocks are
   stripped and `reasoning_content` / `thinking` fields are never read. Hidden
   reasoning is billed inside the provider's output token count, so `usage_log`
   and the spend history (`spend_history_service`) already include it with no new
   field.

## 3. Transcription (ASR)

Picked per drama by `asr_backend_choice` (validated in
`services/transcribe_service`); the job plumbing lives there, the models in the
root modules below.

| Choice | Code | What it does |
|---|---|---|
| `whisper` (default) | `whisper_transcribe.transcribe_for_timing` (`mixed_language.transcribe_mixed_whisper` when Mixed languages is on), called directly by `transcribe_pipeline` | local faster-whisper with VAD segmentation; `whisper_models.load_whisper_model` falls back from GPU to CPU. `asr_backend.WhisperBackend` is a thin wrapper for registry callers (compare, benchmark, real-model check); its own defaults (`medium`, 2000 ms silence) are not the title defaults (`large-v3`, 300 ms from `transcribe_service._DEFAULT_TUNING`) |
| `qwen3_asr` | `asr_backend.Qwen3ASRBackend` | re-transcribes Whisper's segments and replaces only the text, keeping Whisper's timing; runs on transformers 5.15+ through `qwen3_native.py` (the `-hf` checkpoints; no `qwen-asr` package); batching (`qwen_asr_batch_size`) is honoured whenever it can run (`effective_qwen_batch_size`). `qwen3_asr_vad` and `qwen3_asr_long` are the speech-detection variants; none is picked unless the title saves it |
| `anime_whisper` | `asr_backend.AnimeWhisperBackend` | Japanese only, opt-in, personal non-commercial use: speech spans, 30 s windows decoded with timestamps off, forced alignment, words placed in fine speech spans. No Whisper pass, no prompt. See "anime-whisper in the app" in `docs/asr-experiments.md` |
| Groq (`use_groq` flag, not a backend choice) | `whisper_transcribe.transcribe_with_groq` | uploads the whole file to Groq's hosted Whisper; needs a Groq key; one blocking call with `timeout=600` |

`BACKENDS` / `get_backend` in `asr_backend.py` are the registry: every
selectable backend by its stored `asr_backend_choice`, and `get_backend` raises
`ValueError` for an unknown name. There is no separate experimental list; the
choices `transcribe_service` accepts are
`asr_options_service.ASR_BACKEND_CHOICES`, and removed backends are marked by
`asr_options_service.REMOVED_ASR_BACKENDS`. Groq is not in the registry: it is a
flag on the Whisper path in `transcribe_service`.

A title saved with a removed backend (`REMOVED_ASR_BACKENDS`: `moss_td`) runs and
displays as the backend a title with no saved choice gets
(`asr_options_service.stored_asr_backend`: always `whisper`, see
below), with `removed_asr_backend_notice()` shown in the Transcribe stage. The saved value is not rewritten.

Alignment is a separate choice (`alignment_method`): `whisper_diff` (the
default, `line_alignment.align_transcript_to_timing`) or `qwen3_forced_align`
(`forced_align.align_with_qwen3`). The forced aligner reuses the coarse pass to
bucket lines into chunks of at most `MAX_CHUNK_SECONDS` (60 s), refuses segments
past `HARD_CAP_SECONDS` (300 s, the aligner's own limit), and falls back to the
coarse timing with `TIMING_FALLBACK_NOTE` only when a line's unit starts go
backwards or none of its units got a width. A zero-length unit with room to
spread into is repaired (`TIMING_REPAIRED_NOTE`); one between touching
neighbours stays zero-length and the line keeps the aligner's other times.

`vad_segments.py` (`speech_spans`, `merge_close`, `cap_spans`) builds Silero
speech spans and cuts long ones at the quietest point. `Qwen3ASRVadBackend`
(`asr_backend_choice` `qwen3_asr_vad`, opt-in) uses it to feed Qwen3 spans of
at most about 15 s instead of Whisper's segments. `Qwen3ASRLongBackend`
(`qwen3_asr_long`, opt-in: a title that never chose a backend uses `whisper`) runs the same stages with gentler speech
detection (threshold 0.35, no minimum span, 300 ms padding), spans packed into
windows of up to 30 s, one line per sentence (`asr_backend.SENTENCE_SPLIT_RULES`) and
the forced aligner always on, so line length comes from the text and aligned
timings rather than from where the detector found a pause.

The per-title "Split lines by sentences" option (`split_by_sentences`) does the
same for Whisper and Qwen3 ASR: Whisper's speech detection splits only at 2 s
pauses (`asr_backend.SENTENCE_SPLIT_MIN_SILENCE_MS`, faster-whisper's default) and the
lines are cut by `asr_backend.SENTENCE_SPLIT_RULES` using Whisper's word timings.
New Chinese and Japanese titles start with it on; existing titles keep their value.
It has no effect on other backends (the Transcribe toggle says so).

Every line cut goes through `long_line_split.split_long_segments`: sentence ends,
then commas and spaces, then real word pauses, and last equal runs of characters
with proportional times, flagged `timing_uncertain` ("times are approximate").
Review's Re-split, Resegment and the transcribe-time split share that order.

`mixed_language.py` backs the "mixed languages" option (`mixed_languages` in
the ASR options): language is detected per speech span, the text's script is
checked against it, and a span that disagrees is retried once in the title's
language. A line is given a `lang` only when it differs from the title's, and
one that still can't be confirmed gets the `language_uncertain` flag.

**Model folders and offline use.** Settings > Advanced > Offline, paths and limits > "Offline Whisper model folder"
(`whisper_model_path`, read by `settings_service.get("whisper_model_path")`) is
passed as `local_model_path` and used instead of a download. Downloads honour an
HF token (`hf_token` key, `HF_TOKEN`). In portable mode `portable.py` redirects
`HF_HOME`, `TORCH_HOME` and `BAIHE_AUDIO_SEP_MODEL_DIR` under one
`model_cache/` folder so copying the app folder carries the models. Qwen3 ASR
and the Qwen3 aligner download from Hugging Face on first use; a blocked
`huggingface.co` becomes `ModelDownloadError` with a DNS-blocker diagnosis.

## 4. TTS and dubbing at a glance

Voices are in `voice/dub.py` and narration in `voice/dub_narration.py`; this page only maps them.

- **Voices:** `CLONE_ENGINES` = `omnivoice`, `qwen3_tts`, `chatterbox`. All three are in
  `LOCAL_MODEL_ENGINES` and `VENV_ENGINES`: each installs into a folder of its own
  (`voice_venv`) and `voice/voice_worker.py` speaks one batch per engine.
  `clone_engine_supports_language` gates original-language narration (zh/ja/ko).
  `clone_map_from_characters` builds one entry per speaker; a speaker with
  no clip gets an OmniVoice designed voice. Emotion tags do not reach the
  voice engine; they only steer translation.
- **Removed engines:** `REMOVED_VOICE_ENGINES` (Edge TTS, Piper, F5-TTS, TADA, GPT-SoVITS; Chatterbox came back as a `VENV_ENGINES` engine). A
  stored `clone_engine` or request naming one gets `removed_engine_message`;
  nothing is rewritten or deleted.
- **Narration:** `dub_narration.build_narration_track` (in `voice/dub_narration.py`)
  synthesizes the lines in order and concatenates the clips into
  `narration_track.flac` (an older title's `narration_track.wav` is still read); there is no fitting to subtitle timing. The run is
  `services/listen_service.py`. `export_narration_m4b` builds the audiobook.
- `pydub` (joining clips) is in `diagnostics.OPTIONAL_DEPENDENCIES`; the voice engines'
  packages are not, because they live in their own folders.

## 5. Shared paths

The API calls these shared functions: `engine_backends.engine_registry.get_engine`,
`FallbackEngine`, `redact_secrets`, `estimate_cost_for_engine`,
`settings_service.resolve_key`, `transcribe_service` (including
`stored_whisper_size`, `build_auto_initial_prompt`, `require_qwen3_packages`),
`engine_routing_service`, `translate_service` and `engine_cap_applies`. Keys
resolve through `settings_service.resolve_key` (`ENV_NAMES`: `BAIHE_*_KEY`
first, then the provider's own variable; the Gemini key deliberately does not
fall back to `GOOGLE_API_KEY`, nor the OpenAI-compatible one to
`OPENAI_API_KEY`). Ollama's URL comes from `ollama_url` / `BAIHE_OLLAMA_URL`.

## 6. Adding an engine: checklist

1. **Class** in the matching `engine_backends/` module (or a new one), with
   `name`, `supports_reference`, `last_usage`, and `translate_batch(zh_lines,
   context)` built on `request_translations_with_retry(...,
   engine_name=...)`. Raise
   `ContentModerationBlocked` on the provider's structural refusal signal.
2. **Registry:** add it to `ENGINES`, `ENGINE_CAPABILITIES`, `ENGINE_NOTES`,
   and, if free or keyless, `FREE_ENGINES` / `KEYLESS_ENGINES`; if it cannot
   follow instructions, `TRANSLATION_ONLY_ENGINES`. Add models and prices to
   `pricing.py` (`PRICING_PER_MILLION_TOKENS`) so cost estimates and caps work
   (`UNPRICED_ENGINES` if nobody can know them); `_CAP_ENGINES` in `translate_run_service`
   takes every engine outside `FREE_ENGINES` by itself. Add a bulk provider only if
   the vendor has a batch API (`bulk_translate.BULK_ENGINES`).
3. **Settings and keys:** an `ENV_NAMES` entry in `settings_service`, the
   matching `SECRET_ENGINES` entry in `frontend/src/pages/settingsKeys.ts` and
   a label in `frontend/src/labels.ts`; `tests/test_engine_key_lists.py` checks
   both sides. Add `ENGINE_MODEL_DICTS` in `translate_service` if there is a
   model picker.
4. **Key handling:** key in a header (or the SDK client), never a URL;
   `timeout=` on every call (use `SDK_REQUEST_TIMEOUT` for slow replies);
   `redact_secrets` on any error text; capped read for unbounded bodies. Add
   the key shape to `redaction._SECRET_PATTERNS` if it has a recognisable prefix.
5. **Diagnostics:** register any new optional package in
   `diagnostics.OPTIONAL_DEPENDENCIES` in the same change.
6. **Routes and permissions:** if you add an API route, give it exactly one of
   `require_permission(...)`, `public_route()`, `local_only()` or `authenticated()` and update the
   route table in `route-permissions.md`.
7. **Tests:** mocked only (no network, GPU or keys). Patch the module that uses
   a name. Cover the id-keyed path (a short reply must blank only its own
   line), the refusal signal, rate-limit backoff, secret redaction, and the
   timeout rule (`test_static_analysis.py` covers the last for files it lists).
   Use `isolated_db` for anything touching the database.
- **`alignment_check.py`** is the optional source-match pass `translate.translation_finish.finish_translation_run` runs on the lines a Workspace translate run wrote, only when `translate_alignment_check` (default on) is on: `settings_service.alignment_embedder()` hands it an `embed_texts` function over Ollama's `/api/embed` (`bge-m3`, batches of `EMBED_BATCH` 32; a text Ollama 0.24 fails on with HTTP 500 is embedded in pieces of `PIECE_CHARS` and averaged). A line with no other flag gets flag `source_mismatch` when its source/English cosine similarity is under `MIN_SIMILARITY` (0.55), or when the source of the line just before or after scores `NEIGHBOUR_MARGIN` (0.08) higher against its English than its own (the neighbour test, for a reply that slid one line). 0.55 comes from 14 hand-written zh/ja/ko pairs (right 0.79-0.95, another line's English at most 0.68), not from real series, so it flags for a look and cannot catch subtle errors (a flipped meaning scored up to 0.88). When the run's engine is an AI model (`supports_reference`), `alignment_judge.judge_for` sends the lines the looser `CANDIDATE_MARGIN` (0.03) doubts, with their neighbours, to that same engine in requests of `JUDGE_BATCH` 15; its "shifted"/"wrong" flags the line with `JUDGED_NOTES`, and its "ok" clears a doubt only above the 0.55 bar. These requests are billed and logged like the translation (`_usage_logger`), stop at the monthly cap or after a run that stopped at its own cost cap (that cap does not count them otherwise), and are priced before the run as `alignment_check_usd` (`alignment_judge.estimate_tokens`, from measured runs), shown only while bge-m3 is installed (`settings_service.source_match_model_present`, cached 30 s). The check reports "Checking source match: N of M lines" and its own timing stage; a Cancel during it stops the embedding and the judge between requests and ends the job cancelled with `CHECK_STOPPED_MESSAGE` (the translation and its version stay saved; the episode summary is skipped). Review (`checkQueueModel.ts`) turns each note into a plain sentence and keeps the scores behind Details. A missing model or server returns None and skips the check. The off-peak bulk run (`bulk_poll`) does not pass `embed_texts`.
