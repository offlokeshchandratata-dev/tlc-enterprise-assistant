# Payments API Runbook

Owner: Payments team. On-call rotation: #payments-oncall. Service: payments-api.

## Architecture

The payments-api is a stateless Python service running on Kubernetes behind the internal load balancer. It talks to the payment gateway (Stripe proxy) through a connection pool of 50 connections per pod, and stores transactions in the payments PostgreSQL cluster.

## 502 Bad Gateway errors

A spike of 502 errors from payments-api almost always means the upstream gateway connection pool is exhausted or the pods are restarting.

1. Check the "Gateway pool utilisation" panel on the Payments Grafana dashboard. Utilisation above 90 percent confirms pool exhaustion.
2. Check recent deploys with `kubectl rollout history deployment/payments-api -n payments`. Most pool exhaustion incidents started within 30 minutes of a deploy.
3. If a deploy is the likely cause, roll back with `kubectl rollout undo deployment/payments-api -n payments`.
4. If no deploy happened, restart the pods gradually with `kubectl rollout restart deployment/payments-api -n payments` to release leaked connections.
5. If errors continue for more than 15 minutes, page the payment gateway vendor through the vendor escalation process and declare a SEV2 incident.

## High latency

P95 latency above 800 ms usually comes from slow queries on the transactions table. Check pg_stat_statements for the top queries and confirm the index on transactions(merchant_id, created_at) exists.

## Scaling

The HPA scales payments-api between 4 and 30 pods at 65 percent CPU. During sales events, pre-scale to at least 12 pods one hour before traffic ramps.
