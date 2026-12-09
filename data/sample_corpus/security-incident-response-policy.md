# Security Incident Response Policy

Confidential. Owner: Security team.

## Reporting

Any suspected security incident must be reported to the security on-call through the #sec-incident channel within 15 minutes of discovery.

## Severity levels

A security SEV1 involves confirmed customer data exposure. A SEV2 involves a compromised internal credential without confirmed data exposure.

## Containment

For a compromised credential, revoke the credential immediately, rotate any secrets it could access, and preserve logs for at least 90 days for forensic review. Legal must be notified within 24 hours of a confirmed customer data exposure.
