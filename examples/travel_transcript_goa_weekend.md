# Example Transcript: Goa Weekend End-to-End

## 1) Plan + flight + hotel + activities

```bash
sb travel plan "Plan Goa weekend from DEL to GOI on 2026-04-10 to 2026-04-13 under 60000, compare flight + hotel + add activities" --debug-sections
```

Expected behavior:
- Router detects multi-intent (`flights`, `hotels`, `activities`)
- Journey stage resolved to `shopping_compare`
- Compare sets emitted for each LOB (3-7 options)
- Activities can run via stub adapter + optional `web_search` grounding
- Full trace includes intents, slots, plan steps, tool calls, decisions, outcome

## 2) Booking gate (requires explicit approval)

```bash
sb travel plan "Book the selected flight and hotel for Goa weekend" --debug-sections
```

Expected behavior:
- Journey stage resolves to `booking_payment`
- Side effects are blocked until confirmation and surfaced in `approval_items`

```bash
sb travel plan "Book the selected flight and hotel for Goa weekend" --confirm-side-effects --debug-sections
```

Expected behavior:
- Approval gate allows booking flow
- Booking response includes `booking_id`/`pnr` (or handoff)
- Payment is redirected to secure hosted page (never collect card details in chat)

## 3) Post-booking change flow

```bash
sb travel plan "Change my Goa hotel check-in date to 2026-04-11 and check cancellation penalty" --confirm-side-effects --debug-sections
```

Expected behavior:
- Journey stage resolves to `post_booking_management`
- Modification/cancellation actions pass through approval gate
- Penalty policy shown or marked as `policy unknown; requires provider confirmation`
