# Auth Service Troubleshooting Guide

Service: auth-service. Owner: Identity team.

## Users cannot log in

Login failures across all users are usually caused by an expired signing key or by the Redis session store being unavailable.

1. Check the JWKS endpoint `/.well-known/jwks.json` returns at least one active key.
2. If the active key expired, run the key rotation job `auth-keys rotate --promote` and wait two minutes for caches to refresh.
3. Check Redis session store health in the Identity dashboard. If Redis is down, logins fail with error AUTH-503.
4. Confirm the clock on auth-service pods is synchronised; token validation fails when clock skew exceeds 60 seconds.

## Token expired errors

Access tokens expire after 60 minutes and refresh tokens after 14 days. Clients receiving error AUTH-401-EXPIRED must use the refresh token flow rather than asking the user to log in again.

## Single sign-on (SSO) failures

SSO failures for one customer usually mean their identity provider certificate rotated. Ask the customer to upload the new SAML certificate in the admin console.
