# Dedicated speech-to-text in Pix-H

Dedicated ASR is off by default. Configure a provider with an OpenAI-compatible `POST <baseUrl>/audio/transcriptions` endpoint and a bearer API key. Pix-H only offers exact provider/model pairs with affirmative speech-to-text task evidence. A model name containing “ASR” or audio-input support is not evidence.

## Configure and opt in

1. Save the provider URL and API key through **Settings → Login Keys**. ASR supports HTTPS, or HTTP on loopback for local servers. The URL is the API root (for example, `https://example.com/v1`), not the transcription route.
2. Establish task evidence using either of these methods:
   - **Provider catalog:** In the composer model picker, open **Multimodal defaults → Audio**, choose a **Transcription provider**, and click **Check transcription models**. The same check is available through the local `POST /api/settings/composer-models` route with `{"verify_asr":"your-provider-id"}`. Pix-H queries that provider’s saved `/models` endpoint with its saved key. Differentiated `sub_type` results are also supported on SiliconFlow or when the provider’s `models.json` entry sets `"pixTaskCatalog": "sub_type"`. A catalog that ignores the filters is not evidence. The check never uploads audio or changes the Audio default.
   - **Explicit provider configuration:** If the provider documents that a particular model supports this endpoint but omits task metadata from its catalog, add `"pixModelTask": "speech-to-text"` to that **exact** model object under the provider’s `models` list in your Pi `models.json`. Keep its existing fields. This is a user-supplied declaration, not a live test of the endpoint.
3. Refresh Pix-H and open the composer model picker → **Multimodal defaults → Audio**. Choose the verified **· ASR** entry. Set Audio back to **Auto** to turn dedicated ASR off. For a one-off MCP call, use `analyze_media` with an audio path and `model: "provider/full-model-id"` instead.

With the dedicated default selected, attached audio is transcribed before the chat model answers. The transcription provider receives the audio and selected model ID, not the chat question, original filename, or local path. The chat model receives the transcript instead of raw audio. This does not enable ASR for video or provide acoustic analysis, speaker attribution, or timestamps.

The selection is pinned to the configured endpoint and credential. If either changes, verify the new catalog if needed, then switch Audio to **Auto** and reselect the ASR model. Pix-H reports an unavailable or failed ASR selection without forwarding the recording to another provider or retrying the upload. This is also true when the chat model supports native audio.

Uploads are capped at a 100 MiB source, at most 12 multipart audio segments of up to 3.2 MB each, and bounded response sizes and timeouts. Small MP3/WAV/FLAC files can be uploaded directly. Other supported audio formats and larger files require FFmpeg for local conversion or segmentation. A file that exceeds the segment limit should be split before attaching.
