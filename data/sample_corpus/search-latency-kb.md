# Search Service Latency Spikes

Knowledge base article. Service: search-service. Owner: Search team.

## Symptoms

Search queries take longer than two seconds and the search-service P99 latency alert fires.

## Causes and fixes

1. Elasticsearch garbage collection pauses: check the JVM heap usage panel. Heap above 85 percent causes long GC pauses; add data nodes or reduce shard count.
2. A reindex job running during business hours: pause the reindex job from the search admin console.
3. Expensive wildcard queries from a single client: enable the query cost limiter for that client.
