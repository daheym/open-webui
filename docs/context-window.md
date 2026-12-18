# Context window

Look for the ring just left of the model picker in the message composer.
Select it for the token count, remaining space, window size and the source of
each reading. The composer uses the smallest known window when several models
are selected. Use the model list in the panel to inspect the others.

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
