# Kafka Consumer Lag Runbook

Owner: Platform team. Applies to all services that consume from the shared Kafka cluster.

## Detecting lag

Consumer lag is shown on the "Kafka consumers" dashboard. An alert fires when lag for a consumer group exceeds 10,000 messages for ten minutes.

## Common causes

1. A slow downstream dependency (database or external API) makes each message take longer to process.
2. A poison message makes the consumer crash and restart in a loop. Check the dead-letter topic for the consumer group.
3. Too few consumer instances for the partition count. A consumer group can use at most one consumer per partition.

## Remediation

Scale the consumer deployment up to the number of partitions. If a poison message is the cause, move it to the dead-letter topic with the `kafka-dlq move` tool and restart the consumers. Never reset offsets in production without approval from the Platform team lead.
