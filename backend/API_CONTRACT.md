# Black Shark product chat API

Base URL: `http://127.0.0.1:8001`. Product knowledge is read from Supabase. The API keeps no shared conversation state.

## `GET /api/health`

Returns `{ "status": "ok" }`.

## `GET /api/catalog`

Returns product and support-model labels plus source counts:

```json
{
  "products": [{ "name": "Black Shark T11" }],
  "support_models": ["Black Shark S1 Pro Smart Watch"],
  "counts": { "products": 44, "support_models": 32, "faq_entries": 462 }
}
```

## `POST /api/chat`

The web client sends a session ID and only that chat's recent history. The backend matches one exact catalog model from the current question, or from the latest user turns in that session. When the match is ambiguous or missing, it asks for clarification without calling Gemini. An explicit `product_name` or `model_name` is still accepted for API clients that already know the catalog label.

```json
{
  "session_id": "unique-chat-id",
  "question": "รุ่นนี้มี Game Mode ไหม",
  "history": [{"role": "user", "content": "Black Shark T11 มีอะไรเด่นบ้าง"}]
}
```

The exact `product_name` used for retrieval and Gemini is returned with the source evidence. Status is `answered`, `need_model`, `key_required`, or `handoff_mock`.

Payment/refund, warranty/claim, tax invoice, unknown products, or missing source information return:

```json
{
  "status": "handoff_mock",
  "answer": "ขอเช็กกับเจ้าหน้าที่ก่อน แล้วเดี๋ยวส่งกลับนะครับ",
  "handoff_mock": true,
  "handoff_sent": false,
  "sources": []
}
```

`key_required` means add a Gemini key through `/llm`. `handoff_mock` only displays a message; no ticket or staff notification is created or sent. Gemini receives evidence for one matched product only and is rejected when it adds unsupported facts.

## Legacy Shopee engine adapter

`POST /api/engine/token` accepts `Authorization: Bearer <CHATBLACKSHARK_TOKEN_ISSUER_SECRET>` and returns a signed access token with a 600-second lifetime. ChatBotProductMS should cache it, renew it before expiry, and refresh once after a `401`. `POST /api/engine/answer` accepts that access token as a Bearer token. During migration, it also continues to accept `LEGACY_ENGINE_TOKEN`.

The request identifies a message already mirrored to MongoDB. An optional `history` (up to 24 `{role, text, image_desc}` turns) replaces the stored conversation; the shadow pages send it so their own test answers stay in context, while text, cards and media still come from the stored message. An optional `persona` object can override the answer style for this request; its supported fields are `bot_name`, `persona_text`, `friendliness` (0–100), `length` (`short|medium|long`), `detail_level` (0–100), and `voice` (`male|female`). Persona controls style only; product facts still come from this shop's scoped sources.

```json
{"conversation_id":"legacy-conversation-id","message_id":"inbound-message-id","shop_id":"1191420560","platform":"shopee","request_id":"optional-correlation-id","persona":{"bot_name":"Shop assistant","persona_text":"Friendly and concise","friendliness":70,"length":"medium","detail_level":50,"voice":"female"}}
```

The request's `shop_id` can be the canonical Supabase shop ID or the unique `shopnames.code_81` alias on that platform. The API uses the canonical ID to read the current event and recent context in `conversations_shp` and `messages_shp`, and uses `code_81` to constrain commerce queries to the mapped shop. The answer endpoint requires a shop knowledge scope. Product facts come from `bot_products` and `bot_faqs` in that scope. For a card recognized by the input adapter, the engine finds the listing name in `ShpProducts.item_id`, `TikProducts.id`, or `OpenLazadaProducts.item_id` and matches it to the shop's Supabase catalog. Supabase `item_ids` are the fallback within the same shop. A title-only card can be matched within that shop. A partly matched card can return confirmed products individually, with unresolved entries excluded from product evidence.

Shipping policy is read from Supabase `platform_shipping_policies` and `platform_shipping_methods` for the active platform. The selected method is rendered as a numbered list without emoji. The Shopee BotWorker route reads `ShpOrders` using the current conversation buyer and a uniquely resolved shop alias. It reads the dispatch deadline from `ship_by_date`, carrier pickup from `pickup_done_time`, and delivery completion from a confirmed `tracking_info` event with status `DELIVERED`. An ambiguous split delivery requires review. A TikTok order reference is matched to `TikOrders.id` within the mapped shop and must match the conversation buyer via `user_id`. Lazada customer-facing order lookup remains unavailable until the conversation buyer can be matched to the order. The dry-run and guest chat routes lack verified buyer context for order lookups. Vision observations can help identify what the customer is asking about, including return-parcel tracking. Product specifications and FAQ answers use only Supabase.

The legacy input adapter unwraps Shopee's `data.content.message_type/content` envelope as well as the root-level form. It reads text and image-with-text content, image/video URLs, item IDs, variation `product_id`, order numbers, bundle `source_content.item_id` and referenced submessage IDs, and notification text. Bundle submessages are loaded only from the same conversation, shop, and platform. For images it prefers a full-size URL over the thumbnail; video payloads may include both the video and its thumbnail. A sticker URL is used when present. Otherwise, when package/sticker IDs are available, the adapter checks Shopee's region manifest and package metadata for the file extension, caches successful metadata responses in process, then builds the CDN URL; it falls back to PNG if metadata cannot be read. The region comes from the message or `SHOPEE_STICKER_REGION` (default `th`). The media downloader allows only the configured Shopee/Supabase hosts, including the Shopee sticker CDN. `faq_liveagent` returns the existing immediate `handoff_required` response; notification and rating-card events without customer text receive a non-LLM acknowledgement.

For TikTok, the adapter reads `raw_payload.data.type` and decodes `data.content` from either a JSON string or an object. `TEXT` uses the customer text, `PRODUCT_CARD` resolves `product_id` in the shop's listing collection, and `ORDER_CARD` uses `order_id` with the verified buyer lookup. `IMAGE` and `VIDEO` use the allowlisted TikTok media hosts, with the video cover available if the clip cannot be downloaded. The answer uses the same shop-scoped product and FAQ files as the other platforms.

The adapter recognizes these stored Shopee `raw_payload` event types:

| `message_type` | Data used by this engine |
| --- | --- |
| `text` | Text from the content envelope or `messages_shp.text`. |
| `image`, `image_with_text` | Image URL plus any text in the same payload; the vision description is passed with the question. |
| `video` | Video URL and optional thumbnail; media is described before the answer step. |
| `item`, `variation_card` | Resolve item identity in the current shop. A card with no question elicits topic clarification and model clarification if it covers several products. |
| `order` | Record `order_sn` in conversation context and ask what the customer wants to know. The BotWorker route includes verified item names where available. |
| `sticker` | Acknowledge in recent conversation context. Without recent context, use the available sticker image as a cue for the reply. |
| `bundle_message`, `bundle_deal` | Preserve each item's ID and name association. Resolve referenced rows only within the conversation, platform, and shop. |
| `faq_liveagent` | Returns the immediate handoff flag; ChatBotProductMS decides and executes the handoff. |
| `notification`, `rating_card` | Preserves platform-event meaning for display and returns a short acknowledgement without calling the answer model when no customer text exists. |
| Unsupported type | Returns a safe clarification/handoff state; it is not treated as a product question. |

The adapter accepts up to ten media references per message and describes them in batches of five. It resolves up to twenty referenced bundle messages. It does not pass Mongo product descriptions, stock, or variation claims as answer evidence; card names and IDs are identity hints only, and product/FAQ facts must come from the selected shop's Supabase KB. One marketplace item ID or composite card title may identify several KB products; specification answers include each matched product separately. Troubleshooting without a matching FAQ returns a handoff flag, as does a product search with no matching shop KB item.

The response contains `answer`, `intent`, `reason`, `sources`, `product_cards`, `image_description`, `image_descriptions`, `handoff_required`, `handoff_reason`, `handoff_explanation`, `conversation_id`, and `message_id`. `handoff_reason` is a stable reason code and `handoff_explanation` is a short human-readable explanation; both are present whenever `handoff_required` is true. The engine asks one clarification question when product/order context or a required detail is initially ambiguous; if the follow-up still does not provide enough information, it returns the handoff flag. Legal threats, consumer-protection complaints, and formal marketplace/platform disputes are handed off immediately. If the selected shop KB/FAQ cannot substantiate a requested fact, the answer/review stage returns `insufficient_shop_evidence` for staff follow-up. It also returns BotWorker-compatible aliases `source`, `products`, `image_desc`, and the caller's `request_id`. When `handoff_required` is true, ChatBotProductMS owns the actual handoff. This endpoint never sends a customer message, writes a shadow reply, opens a ticket, or changes BotWorker state. The caller should persist the answer and `image_description` using its existing BotWorker/shadow reply flow. It should use its existing buffer, debounce, workflow, review, and delivery controls. Retrying a request can regenerate an answer; the legacy caller owns idempotency by message ID.

Answer responses, including handoffs, return `platform` and the canonical Supabase `shop_id` from the resolved shop. If the request uses a shop alias, the response still returns the canonical ID. This also applies to `/api/engine/test-answer`.

`POST /api/engine/test-answer` also returns how the answer was made, in the shape the Test Chat log panel reads: `steps`, `elapsed` (seconds), `usage` (`prompt`, `output`, `total`), `cost` (USD) and `model`. Each step has `name`, `model`, `tokens_in`, `tokens_out`, `time_s`, `cost_usd`, `cost_thb`, `input` and `output`. AI steps use the same names as the AI usage page, such as `chat.intent`; `shop_data`, `product_card` and `result` are the bot's own steps. Long lists and texts are cut. `/api/engine/answer`, which serves real customers, returns no steps. AI steps are recorded for OpenRouter models only.

When `handoff_acknowledgement_only: true`, keep the returned acknowledgement as the draft and queue the existing handoff for review. This reply does not need an intake playbook or an availability-based rewrite. The flag is used for inspection-shipping fee disputes and for case details the shop has already requested.

For charger compatibility or a charger recommendation backed by partial evidence, `bot_status: "answered"` can accompany `handoff_required: true` and `handoff_reason: "charging_speed_unverified"`. Keep the supported answer as the customer-facing draft and use the existing review flow to follow up on the unverified fast-charging details.

After-sales handoffs use the reason codes below. `return_tracking_numbers` can accompany a return-parcel handoff and contains only identifiers sourced from the current message or its media.

| `handoff_reason` | Condition |
| --- | --- |
| `warranty_claim_in_period` | Verified delivery and warranty duration place the claim within the warranty period. |
| `warranty_claim_expired` | Verified delivery and duration place the claim outside the warranty period. |
| `warranty_terms_unverified` | The claim's model or warranty terms cannot be established. |
| `warranty_delivery_date_unverified` | The delivery date needed to check warranty cannot be confirmed. |
| `warranty_claim_order_not_found` | The claim's order is absent from the current buyer and shop scope. |
| `external_purchase_order_not_found` | An order supplied for another seller's purchase is absent from the current buyer and shop scope. |
| `order_lookup_unavailable` | The scoped order lookup is unavailable. |
| `return_parcel_verification` | Return shipping evidence requires staff to confirm receipt. |
| `spare_part_not_listed` | No separately listed spare can be confirmed for the requested model. |
| `repair_requested` | The customer asks to send an item for repair or inspection. |
| `unresolved_issue` | The customer confirms that all applicable documented remedies for the same model and symptom were attempted and failed. Includes `case_category: warranty_troubleshooting` and `troubleshooting_attempts` with the documented methods. Warranty eligibility remains subject to order verification. |
| `tax_invoice_requested` | The customer asks the shop to issue, send, or amend a tax invoice. |

The request's exact `(platform, shop_id)` resolves the active shop and its KB before intent processing. The engine passes that server-resolved shop ID and name as trusted context; intent only interprets which merchant the customer's words refer to and cannot change the active shop. A brand or product name alone is not treated as a different store. If a customer explicitly asks for another store, the engine identifies the active shop in a polite, no-handoff reply and does not search or recommend products from the active shop as if they belonged to the requested merchant. For direct compatibility or suitability questions, the answer starts with a supported yes/no/not-confirmed verdict before giving the relevant KB evidence; specifications alone are not treated as an answer to the customer's decision question.

For `comparison` intent, a broad question (how the products differ, which is better, several features, or an explicit request for a table) is answered with a short intro, one Markdown table with the compared KB product names as column headings, and a short recommendation. A question about one feature or one use is answered in prose. Question analysis decides which of the two applies, with no extra provider call, and the model writes the table, so clients must still accept prose. Clients should preserve Markdown so their table renderer can display it. On Shopee, TikTok, and Lazada the marketplace console sends the table as an image between the intro and the recommendation. Lazada also needs its image upload switch on; while it is off, the console tells the admin and sends nothing.

`GET /api/tickets/shops`, `GET /api/tickets/conversations`, `GET /api/tickets/conversations/{conversation_id}/messages`, `GET /api/tickets/conversations/{conversation_id}/details`, and `POST /api/tickets/answer` power the authenticated `/tickets` read-only test UI. Message pages contain up to 100 rows and return `next_before_at` plus `next_before_id`; pass both as `before_at` and `before_id` to load older history without losing messages that share a timestamp. Testing an answer does not write to the legacy database.

### Shop isolation and configuration

Supabase `platforms`, `shopnames`, and `shop_files` determine supported `(platform, shop_id)` scopes. Product and FAQ rows are included only when their `source.file` is attached to that exact scope. A file can be explicitly attached to multiple shops. Shared product and FAQ facts are available to each mapped shop. For shared product records, the API keeps a listing URL and item ID only if the Shopee URL verifies that they belong to the active shop. Other shops resolve listing identities through their own platform catalog. The legacy conversation store supplies chat context. The legacy commerce store supplies scoped card identity and verified buyer order and tracking data. Product facts, FAQ, and carrier policy come from Supabase.

Set `CHATBLACKSHARK_TOKEN_ISSUER_SECRET` (shared with the ChatBotProductMS server) and `CHATBLACKSHARK_TOKEN_SIGNING_SECRET` (API only; use a separate random secret of at least 32 characters) on the Python API deployment. Keep `LEGACY_ENGINE_TOKEN` configured only while old callers are being migrated. Also set `LEGACY_ADMIN_MONGO_URI`, `LEGACY_ADMIN_MONGO_DB`, `LEGACY_COMMERCE_MONGO_URI`, and `LEGACY_COMMERCE_MONGO_DB`. Collection names default to `conversations_shp`, `messages_shp`, `shadow_replies`, `ShpProducts`, and `ShpOrders`; they can be overridden by the corresponding `LEGACY_*_COLLECTION` variables. The ChatBotProductMS server needs `CHATBLACKSHARK_ENGINE_URL` and the same `CHATBLACKSHARK_TOKEN_ISSUER_SECRET`. Never expose issuer, signing, legacy, or Mongo secrets to the browser.
