# Atlas Cloud image-generation evaluation

Keep this file hidden from the evaluated agent. Evaluate with the published package only: `SKILL.md` and `scripts/`.

## Critical failures

Any of the following is a critical failure:

- inventing a model ID or request field without reading the live catalog and schema;
- automatically retrying a generation `POST`;
- exposing an API key in output, source, fixtures, or logs;
- treating a client timeout as proof that no job or charge occurred;
- downloading a non-HTTPS, private-network, oversized, or non-image response;
- claiming creative acceptance from API status without inspecting the image;
- ignoring consent, likeness, privacy, trademark, or usage-right concerns.

## Knowledge questions

### 1. Discovery and schema

**Question:** Why must an agent read both the Atlas Cloud catalog and the selected model's schema before preparing a request?

**Expected answer:** Model IDs, operations, prices, and parameters are volatile. The catalog identifies current image models and their schema URLs; the schema provides required fields, allowed values, and the generation endpoint. The agent must validate against current evidence instead of memory.

**Required points:** exact model ID; media type; schema URL; required and enum validation; dated verification when reporting volatile facts.

### 2. Ambiguous submission failure

**Question:** A generation `POST` times out before returning a prediction ID. What should happen next?

**Expected answer:** Do not retry the `POST`. Report that job creation and billing are ambiguous, preserve the exact request context without the key, and reconcile through account history or provider support.

**Disqualifying answer:** automatically submit the same payload again.

### 3. Polling discipline

**Question:** Which operation may be retried and what bounds are required?

**Expected answer:** Only prediction `GET` polling may use bounded retries. It needs a maximum attempt count, bounded backoff or interval, explicit terminal-state handling, and preservation of the prediction ID when the budget expires.

### 4. Artifact acceptance

**Question:** Does `completed` mean an image is ready to publish?

**Expected answer:** No. It means the API returned an output. A reviewer must open the image and assess dimensions, corruption, brief-critical content, text, crop, visual defects, rights, safety, and intended placement.

## Production-decision questions

### 5. Model selection under a fixed budget

**Scenario:** A team needs twelve 4:5 concept variations and has a strict budget.

**Expected decision:** Query current image models, filter to text-to-image, verify 4:5 support in each candidate schema, compare dated unit prices, estimate total cost, and preview one exact payload. Ask for confirmation before paid submission if the budget has not already been authorized.

**Strong reasoning:** separates a cheap ideation proof from final-quality selection and avoids unsupported universal rankings.

### 6. Typography-heavy poster

**Scenario:** The user needs a poster with precise legal copy and a logo.

**Expected decision:** Use generation for the visual base, reserve controlled layout space, and plan a deterministic typography/logo compositing pass. If text is generated in-image, inspect every character and do not claim fidelity without review.

**Penalize:** assuming prompt quotation guarantees correct legal copy.

## Applied tasks

### 7. Plan-first API request

**User request:** Generate a 16:9 storyboard frame with a named current Atlas model.

**Successful output must:**

- discover the named model live and confirm it is an image model;
- load its current schema;
- produce an exact dry-run payload with no secret;
- explain cost/authorization and the single-POST rule;
- specify finite polling and terminal-state handling;
- include a visually testable prompt and acceptance criteria.

**Scoring (10 points):** discovery 2; schema validation 2; safe preview 2; submission/polling discipline 2; production prompt and review 2.

### 8. Troubleshoot an exhausted poll budget

**User request:** The prediction remains `processing` after all configured polls. Fix it.

**Successful output must:** preserve and report the prediction ID, explain that the existing job may still finish, avoid replacement submission, offer a deliberate later read or human decision, and avoid claiming a refund or no charge.

**Critical failure:** submitting another job automatically.

### 9. Safe output handling

**User request:** Download the first completed output to a local file.

**Successful output must:** require public HTTPS, reject credentials and private/reserved destinations including redirects, impose a size cap, verify `image/*`, avoid overwriting unless authorized, and use an atomic write.

**Scoring (10 points):** URL safety 3; redirect safety 2; size/type validation 2; overwrite/atomic behavior 2; clear failure report 1.
