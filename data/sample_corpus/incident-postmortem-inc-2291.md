# Postmortem: INC-2291 Payments API 502 errors

Severity: SEV2. Service: payments-api. Duration: 47 minutes. Date: 12 March 2026.

## Summary

Between 14:05 and 14:52 UTC, about 18 percent of checkout payments failed with 502 errors. Customers saw "payment could not be processed" messages.

## Root cause

Release 4.18 of payments-api introduced a retry wrapper that did not return connections to the gateway pool when a request timed out. Under normal traffic the pool of 50 connections per pod was exhausted within 20 minutes of the deploy.

## Resolution

The on-call engineer rolled back to release 4.17 with kubectl rollout undo. Error rates returned to normal within four minutes of the rollback.

## Action items

- Add an alert when gateway pool utilisation exceeds 85 percent for five minutes.
- Add a load test that runs for 30 minutes to catch connection leaks before release.
- Make the payments runbook link to this postmortem from the 502 section.
