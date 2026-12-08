# Solstice UI: Original Refined

This prototype starts from the original `builder/ui` and `builder/receiver/ui` versions, not from the later redesign experiments. The original visual language and information structure are retained. Only redundant information and repeated chrome have been removed.

## Open

- Overview: open `index.html`.
- Builder: open `builder/index.html`. The standalone prototype uses `mock.js`; use `?mock=1&page=orders|new|build|settings` to open a page directly.
- Receiver: open `receiver/index.html`; use `?preview=consent|idle|running|question|paused|done|cancelled|failed` to inspect a state.

All deliverables are inside `design/gemini-ui/`. The existing `builder/ui/`, `builder/receiver/ui/` and packaging code are not modified.

## Builder Cleanup

- Removed the breadcrumb prefix, right-side delivery label, sidebar subtitle, environment version and footer slogan.
- Removed the task-list footnote, package preview icon, base capability chips, output-folder path and repeated build explanation.
- Kept the original left navigation, top page label, five form sections, task table and fixed output summary.
- Moved notes and attachments into an optional collapsed section.
- Moved the signing fingerprint behind an on-demand "view fingerprint" control.
- Removed displayed base installation paths while keeping them available as row tooltips.
- Replaced the build button with the finalized copy "generate installation package" and retained the fixed-goal notice.

## Model Connectivity

The model section is still in the original fourth form section. It adds only:

- A small "test connection" action on the API address row.
- A dropdown submenu under the API address input, styled like the model-name list, listing common official endpoints (DeepSeek, OpenAI, Kimi, Zhipu, Tongyi, Doubao, Hunyuan, Qianfan). Each row shows the URL followed by the vendor in parentheses. Clicking a row fills the address, closes the submenu and runs the connection check; the row matching the current address is highlighted. Keyboard: ArrowDown/ArrowUp/Escape.
- One inline connection status line.
- A model suggestion list attached to the existing model-name input.

The prototype checks models automatically after the API address or API key loses focus. Successful checks show the model count; failed checks stay inline without opening a toast.

Standalone mock behavior returns `deepseek-chat`, `deepseek-reasoner` and `qwen3-coder`. Addresses containing `fail`, `invalid` or `offline` simulate a connection failure.

Native integration should provide:

```js
window.pywebview.api.listModels({ baseUrl, apiKey })
```

```json
{
  "ok": true,
  "data": {
    "models": [
      { "id": "deepseek-chat" }
    ]
  }
}
```

If the bridge method is unavailable, the prototype falls back to `GET {baseUrl}/models` with an optional bearer token. This fallback depends on the endpoint allowing WebView CORS.

## Receiver Cleanup

The receiver is restored to the original 856x700 implementation. The zero-count screenshot link is hidden because receiver screenshot collection is not implemented; all finalized consent, question, stop, completion and failure copy remains unchanged.

## Verification

Rendered in WebView2 at 2x scale:

- Original builder geometry is retained with no horizontal text overflow.
- Optional context is collapsed by default.
- The model check reports "connected, 3 models" and the list expands correctly.
- The build action uses "generate installation package".
- The footer is absent from the original builder layout.
- Receiver consent, question and completion states render in the fixed viewport.
