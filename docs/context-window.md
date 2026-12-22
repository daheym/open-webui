# Context window

Look for the ring just left of the model picker in the message composer.
Select it for the token count, remaining space, window size and the source of
each reading. The composer uses the smallest known window when several models
are selected. Use the model list in the panel to inspect the others.

While a reply streams, **t/s** shows output tokens per second for the active
reply, including streamed reasoning. It updates about twice a second over
the last two seconds of generation. Open the ring to see the rate in the
panel, including in **Ring only** mode. The reading clears when the reply
ends or the stream goes quiet.

Connections configured as vLLM supply live counts. When a provider sends
no live counts, **≈** marks an estimate of one token per four characters.
Prompt processing and time spent waiting for tools are excluded.

## Warnings and preferences

An amber warning appears above the input at **80%**. At **100%** it turns
red and shows how far the input exceeds the limit, if applicable. These
warnings clear as you edit. They leave sending under your control. Leave
room for the reply, since the model may need space for both input and output.

- Open **Settings → Preferences → Context window**, or select **Display settings**
  in the panel. Choose a percentage, used and total tokens, used tokens,
  remaining tokens, just the ring, or hide the controls and warning. Narrow
  screens can hide the short number to keep the picker usable.
- Set **Warn at** from 1 to 100%. Choose 100% to warn only when full.
  **Include draft text** is on by default.
- In the panel, choose **Set display limit** or **Edit display limit** to enter
  the serving limit for this model in tokens. **Use automatic size** removes
  your override. The change only affects your account's display and warnings.
  It leaves the provider's context size and generation settings unchanged.

The meter uses the configured Ollama context size or available model metadata
such as `max_model_len`, `context_length` and `context_window`. A dotted ring
and token count mean that the limit is unknown. Set a limit to get warnings.
The maximum reply length and the automatic compaction threshold have separate
meanings and do not determine the size of the window.

The last usable model report covers the whole request. The meter estimates
changes since that report, including draft text, and accounts for summary
checkpoints on the active branch. Without a report it estimates about one
token per four characters plus message overhead. Estimates are marked with
**≈** or **Estimated**. Tokenization, attached files, images, tools, retrieved
content and hidden instructions can change the true size. The meter makes
no extra inference requests.

## Set up automatic compaction

In **Admin Settings → Features**, enable **Context Compaction** and choose
**Tokens** or **% of context window** under **Automatic compaction**. This
choice is available when the server allows automatic compaction. Existing
token thresholds stay in effect until you change them.

To override the setting for one model, edit the model, open **Advanced Params**
and set **Context Compaction Threshold**. Choose **Default** to inherit again.
An explicit model value takes precedence over default model parameters and
account or chat settings. The chat model determines the window even if a
different model writes the summary.

- Enter a positive whole number of tokens or a whole percentage from 1 to 100.
  At 75%, a 32,768-token window gives a threshold of 24,576 tokens. Compaction
  runs when usage exceeds the threshold on a new turn or between tool calls.
- **Token Cap** limits every threshold. Raise it if you want large models to
  compact later. When the serving window is unknown, the global token
  threshold applies. Personal display limits and warning preferences have
  no effect on compaction. Select the ring with one model selected to see
  the effective threshold under **Compact at**.
- On a new installation, set `CONTEXT_COMPACTION_THRESHOLD_PERCENTAGE` to
  enable percentage mode. Leave it unset for fixed tokens.
  `CONTEXT_COMPACTION_TOKEN_THRESHOLD` defaults to 80,000 and serves as the
  fallback. `CONTEXT_COMPACTION_TOKEN_CAP` defaults to that same token count.
  In a model's JSON parameters, `compact_token_threshold` accepts a number
  such as `24000` or a percentage string such as `"75%"`.

## Compact a saved chat

After a reply finishes, use the **Compact context** button with inward arrows
beside the ring. It asks the configured compaction model or the selected
chat model to summarize earlier messages for future requests. The current
draft stays out of that request. The original conversation and files stay
in the chat. A summary can omit details, so compact before the window fills
and check important facts in the transcript. New, temporary and shared chats
do not offer this button.

The development Compose stack enables manual compaction only. Reaching
the warning or the full window never triggers a summary in this mode. If
the model is offline or returns no summary, the existing context stays
intact. Reconnect the model and try again. Refresh the page if its model
list is stale.

The model-connected trial loads its feature settings at startup. The
offline profile honors saved settings in an existing database. If that
profile previously had compaction disabled, enable context compaction in
the admin features to show the button. The manual-only flag still applies.

For another deployment, enable context compaction in the admin features
and set `CONTEXT_COMPACTION_MANUAL_ONLY=true` on the server to use this
behavior. On a new installation `ENABLE_CONTEXT_COMPACTION=true` supplies
the initial feature setting. The manual-only flag defaults to false, which
keeps the upstream automatic threshold behavior where compaction is enabled.
The meter and warnings also work with compaction disabled.
