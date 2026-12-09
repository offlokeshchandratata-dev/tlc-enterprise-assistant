# Orders API v2 Reference

Public API documentation for partners.

## Authentication

All requests require an OAuth2 bearer token obtained with the client credentials grant from `https://auth.example.com/oauth/token`. Tokens are valid for 60 minutes.

## Rate limits

The Orders API allows 600 requests per minute per client. Requests over the limit receive HTTP 429 with a Retry-After header. Bulk endpoints count as 10 requests.

## Endpoints

- `GET /v2/orders` lists orders, newest first. Supports cursor pagination with the `cursor` and `limit` parameters; the maximum limit is 100.
- `GET /v2/orders/{order_id}` returns a single order.
- `POST /v2/orders` creates an order. Send an `Idempotency-Key` header so retries never create duplicate orders.
- `POST /v2/orders/{order_id}/cancel` cancels an order that has not shipped.

## Errors

Errors use a JSON body with `code` and `message` fields. HTTP 409 means the idempotency key was reused with a different request body.
