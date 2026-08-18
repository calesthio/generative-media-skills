---
name: atlas-cloud-image-generation
description: Discover and run Atlas Cloud image models with live schema validation, plan-first requests, bounded prediction polling, safe downloads, and production review. Use for Atlas Cloud text-to-image or image-generation API work.
---

# Atlas Cloud Image Generation

Use Atlas Cloud as an image-generation gateway when a task benefits from choosing among multiple hosted image model families through one API. Keep model choice explicit: discover the current catalog, load the selected model's current schema, and validate the request before any paid submission.

This skill covers image generation only. Do not use it for video, speech, music, 3D, or OpenAI-compatible chat requests. Do not use it merely to recommend a model when the user has prohibited external calls.

## Operating boundaries

**Documented API facts, verified 2026-08-19:**

- The model catalog is available from `GET https://api.atlascloud.ai/api/v1/models`.
- Image jobs are submitted to `POST https://api.atlascloud.ai/api/v1/model/generateImage`.
- A submitted job is read from `GET https://api.atlascloud.ai/api/v1/model/prediction/{request_id}` until it reaches a terminal state.
- Catalog entries expose a model ID, media type, current price data, and a model-specific schema URL. Model IDs and input fields are volatile; never reconstruct them from memory.
- Authentication uses `Authorization: Bearer $ATLASCLOUD_API_KEY` for job submission and prediction reads.

**Production policy:**

- Treat every generation `POST` as potentially billable. Preview the exact model and payload first and obtain the user's confirmation when cost or creative intent is not already authorized.
- Send the generation `POST` once. Never automatically retry it after a timeout or ambiguous response; an apparently failed client request may still have created a billable job.
- Retry only bounded prediction `GET` polling. Stop on `completed`, `failed`, `timeout`, or an exhausted poll budget.
- Never print, serialize, or commit the API key.
- Download only public HTTPS image URLs, enforce a byte limit, verify an image content type, and write atomically.

## Start with live discovery

The bundled helper requires Python 3.10+ and only the standard library. It is safe by default: `generate` performs catalog and schema reads, prints the exact request plan, and does not submit unless `--submit` is present.

List current image models:

```bash
python scripts/atlas_image.py models --search "text-to-image"
```

Preview a request:

```bash
python scripts/atlas_image.py generate \
  --model google/nano-banana-2-lite/text-to-image \
  --prompt "Editorial product photograph of a matte-black travel mug on pale stone, soft window light, no text" \
  --param aspect_ratio='"4:5"' \
  --param thinking_level='"minimal"'
```

The preview reads the selected model's schema and rejects missing required fields, unknown fields, or values outside a documented enum. Review the printed JSON before adding `--submit`.

Submit once, poll with a finite budget, and download the first output:

```bash
export ATLASCLOUD_API_KEY="..."
python scripts/atlas_image.py generate \
  --model google/nano-banana-2-lite/text-to-image \
  --prompt "Editorial product photograph of a matte-black travel mug on pale stone, soft window light, no text" \
  --param aspect_ratio='"4:5"' \
  --param thinking_level='"minimal"' \
  --poll-attempts 20 \
  --poll-interval 2 \
  --output ./travel-mug.png \
  --submit
```

`--param KEY=JSON` accepts a JSON value, not an untyped shell string. For example, use `--param seed=42`, `--param enabled=true`, or `--param aspect_ratio='"16:9"'`. Only fields present in the live schema are accepted.

## Choose a model from evidence

Do not use a static "best model" recommendation. Build a shortlist from the live catalog, then compare the current schema and price surface against the production requirement.

1. **Match the operation.** Select a catalog entry tagged for the required operation, such as text-to-image, edit, or reference-to-image. An edit model is not a substitute for a text-only model because its schema may require source media.
2. **Match the output geometry.** Confirm the requested aspect ratio or dimensions appear in the schema. Do not silently crop a generated output to satisfy an unsupported ratio.
3. **Match the iteration budget.** Use current price data to estimate the number of planned generations. Treat catalog pricing as volatile and show the date and unit when cost matters.
4. **Match the quality risk.** For typography, identity consistency, compositing, or fine product details, run a small representative proof before a larger batch.
5. **Record the choice.** Save the exact model ID, payload, prediction ID, review result, and verification date in the production log. Do not save credentials.

## Construct production prompts

The following are production heuristics, not provider guarantees:

- Put the deliverable and subject first: `4:5 product advertisement, one matte-black travel mug...`.
- State composition and hierarchy: subject position, camera distance, negative space, and focal priority.
- Describe observable light and material behavior rather than vague quality adjectives.
- Quote required on-image copy exactly, but plan for a typography review and a design-tool repair pass.
- Express exclusions as concrete visual constraints: `no logo, no watermark, no extra objects`.
- Keep one variable per iteration when diagnosing a failure. Changing model, prompt, ratio, and reference inputs together destroys useful evidence.

### Example: social product visual

**Example intent:** create a 4:5 launch image that leaves clean space for copy added later in a design tool.

**Example prompt:**

```text
4:5 editorial product photograph for a premium travel mug launch. One matte-black stainless-steel mug centered in the lower-right third on pale limestone. Soft overcast window light from camera left creates a narrow highlight along the rim and a natural contact shadow. Upper-left half remains uncluttered warm-gray negative space for later typography. Camera at table height, 70 mm product-photography perspective, realistic metal and stone texture. No text, no logo, no watermark, no extra objects.
```

**Example parameters:** choose a current text-to-image model whose live schema permits `4:5`; use the provider's documented default resolution unless the brief requires another supported value.

**Expected review:** inspect silhouette, rim geometry, material separation, contact shadow, usable negative space, and unwanted marks. If the mug shape is wrong, repair subject geometry before changing lighting.

### Example: storyboard frame

**Example intent:** generate a 16:9 establishing frame for a later motion sequence.

**Example prompt:**

```text
16:9 cinematic storyboard frame at blue hour. A compact electric delivery van enters a quiet coastal town from the left, wet road reflecting practical shop lights, distant ocean visible between buildings. Wide establishing shot, eye-level camera, clear travel direction left-to-right, restrained teal sky and warm storefront contrast. Preserve open road ahead of the van for the next shot. No captions, no logos, no watermark.
```

**Likely failure modes:** a reversed travel direction, unreadable vehicle silhouette, excessive background detail, or no continuation space. Regenerate with one clarified spatial constraint rather than stacking more style terms.

## Poll and recover deliberately

After a successful submission, retain the prediction ID before polling. Interpret terminal states explicitly:

- `completed`: verify that at least one output URL exists, then inspect and optionally download it.
- `failed`: report the provider error and stop. Do not resubmit automatically.
- `timeout`: report the prediction ID and stop. A timeout is not proof that no cost occurred.
- poll budget exhausted: preserve the prediction ID so a human can decide whether to check later. Do not create a replacement job.

For an HTTP timeout during the initial `POST`, do not send another `POST`. Report the ambiguity and reconcile through provider-side history or support if no prediction ID was returned.

## Review the actual artifact

API success is not production acceptance. Open the downloaded image and check:

- pixel dimensions, file format, and corruption;
- prompt-critical subject count, geometry, and spatial relationships;
- text spelling and logo fidelity when either was requested;
- crop safety for the intended placement;
- hands, faces, reflections, repeated structures, and fine edges where relevant;
- privacy, consent, likeness, trademark, and usage-right constraints;
- unexpected watermarks, signatures, or unsafe content.

Reject or repair an output against the brief. Do not describe a technically completed prediction as approved creative work without visual inspection.

## Sources

Official sources used for this skill, verified 2026-08-19:

- [Atlas Cloud live model catalog](https://api.atlascloud.ai/api/v1/models)
- [Atlas Cloud console and API-key management](https://www.atlascloud.ai/console/api-keys)
- [Atlas Cloud model catalog](https://www.atlascloud.ai/models)
- Model-specific schema URLs returned by the live catalog; the helper loads the selected entry's current `schema` URL before validation.
