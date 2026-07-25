"""Chaos Testing module for Scout: a library of 101 industry-standard chaos engineering
experiments (drawn from the taxonomy used by Netflix's Chaos Monkey/Simian Army, the Principles
of Chaos Engineering, Gremlin's attack catalogue, Chaos Mesh, and AWS Fault Injection Simulator,
plus common SRE/game-day practice across data, deployment, security, concurrency/scaling,
observability, and people/process failure modes), an AI-tailored chaos test plan generator, and
two ways to actually RUN one:
  1. A small, safe, consent-gated live resilience probe - never kills processes, exhausts
     resources, or partitions networks; only sends ordinary HTTP/DNS requests (short bursts, tight
     timeouts, odd headers, a plain-HTTP redirect check, a duplicate-request consistency check)
     and observes how gracefully the target degrades. This is the one kind of "chaos" check that's
     safe to run generically against a URL Scout has no infrastructure access to.
  2. A "Get a Runnable Script" generator - for the rest of the 101 experiments (the ones that
     genuinely need infrastructure access Scout can't have: killing a pod, injecting a network
     partition, stressing a host), this produces a ready-to-run script/manifest (Chaos Mesh YAML,
     a bash script using stress-ng/tc/docker, or an AWS CLI/FIS template) tailored to the chosen
     experiment and the user's own environment - Scout never executes it; the user copies it and
     runs it themselves, somewhere they own or are authorized to test.
Split out of app.py; imported and called from app.py's nav router."""
import concurrent.futures
import time
from urllib.parse import urlparse

import pandas as pd
import requests
import streamlit as st

import auth
import bg_jobs
from widget_persist import persist_widget, save_widget
from ai_client import call_model_text, extract_json_object

REQUEST_TIMEOUT = 8
USER_AGENT = "Scout-ChaosResilienceProbe/1.0 (+safe, non-destructive check)"

# Industry-standard chaos engineering experiments, grouped into the categories most chaos
# engineering tooling (Gremlin, Chaos Mesh, AWS FIS) and SRE game-day practice organizes attacks
# into: the original Network/Resource/State/Application taxonomy; Data and Deployment for
# cache/queue/DB and release/config/secrets failures; Security, Concurrency, and Observability for
# auth/access, scaling/contention, and monitoring-blind-spot failures respectively; and
# People/Process for the game-day drills (runbooks, communication, key-person risk, rollback
# decision-making) that round out a genuinely comprehensive resilience program - all of these
# categories, together, cause a disproportionate share of real production incidents relative to
# how often teams actually game-day them.
CHAOS_EXPERIMENTS = [
    # -- Network --
    {"id": "CH-01", "name": "Latency Injection", "category": "Network",
     "why": "Slow dependencies are far more common in production than hard failures, and often "
            "cause worse cascading damage because callers keep retrying/holding resources.",
     "method": "Inject artificial delay (e.g. 500ms-5s) into calls to a specific downstream "
               "dependency or network hop.",
     "hypothesis": "The system keeps serving requests within its SLA (or fails gracefully with a "
                   "clear timeout) when {dependency} responds slowly.",
     "blast_radius": "Start with a single low-traffic route or a canary instance; a small % of "
                     "traffic only.",
     "abort_if": "Error rate exceeds baseline by >5x, or latency breaches your page's SLA for "
                "real users.",
     "metrics": "p50/p95/p99 latency, timeout rate, thread/connection pool saturation.",
     "reference": "Principles of Chaos Engineering; Gremlin (Network attacks)"},
    {"id": "CH-02", "name": "Packet Loss", "category": "Network",
     "why": "Real networks drop packets under congestion; TCP retransmits mask this until it "
            "gets bad enough to matter.",
     "method": "Drop a percentage (start at 1-5%) of packets between two services.",
     "hypothesis": "Retries and timeouts absorb the loss without user-visible errors up to "
                   "{x}% packet loss.",
     "blast_radius": "One service pair, non-critical path first.",
     "abort_if": "User-facing error rate rises, or retry storms start saturating the network.",
     "metrics": "Retransmit rate, request error rate, end-to-end latency variance.",
     "reference": "Gremlin (Network attacks); Chaos Mesh NetworkChaos"},
    {"id": "CH-03", "name": "DNS Failure", "category": "Network",
     "why": "DNS is a single point of failure most teams never test - a resolver outage can take "
            "down everything that depends on it, even if every service itself is healthy.",
     "method": "Simulate DNS resolution failures or very slow DNS responses for a dependency's "
               "hostname.",
     "hypothesis": "The system uses cached/previously-resolved addresses or fails over cleanly "
                   "instead of hanging.",
     "blast_radius": "A single non-critical dependency's hostname.",
     "abort_if": "Requests hang instead of failing fast, or the failure cascades to unrelated "
                "services.",
     "metrics": "DNS resolution time, connection error rate, failover time.",
     "reference": "Chaos Mesh DNSChaos"},
    {"id": "CH-04", "name": "Network Partition (Split-Brain)", "category": "Network",
     "why": "Distributed systems must handle being split into isolated groups without corrupting "
            "data or electing two leaders at once.",
     "method": "Block all traffic between two groups of nodes (e.g. two AZs, or app tier vs. "
               "database tier).",
     "hypothesis": "The system either continues serving reads (with clear staleness) or fails "
                   "closed - it never corrupts data or double-processes writes.",
     "blast_radius": "Non-production or a canary cluster; partition the smallest useful group.",
     "abort_if": "Any sign of split-brain writes, data corruption, or an unrecoverable state.",
     "metrics": "Leader election time, write conflict count, replication lag after healing.",
     "reference": "Principles of Chaos Engineering; Chaos Mesh NetworkChaos (partition)"},
    {"id": "CH-05", "name": "Bandwidth Throttling", "category": "Network",
     "why": "Congested links are common during traffic spikes or noisy-neighbor situations in "
            "shared infrastructure.",
     "method": "Cap available bandwidth between two services to a fraction of normal.",
     "hypothesis": "Large payloads degrade gracefully (compression, pagination, backpressure) "
                   "rather than timing out completely.",
     "blast_radius": "One low-traffic link.",
     "abort_if": "Backpressure isn't respected and queues grow unbounded.",
     "metrics": "Throughput, queue depth, timeout rate.",
     "reference": "Gremlin (Network attacks)"},
    {"id": "CH-06", "name": "Connection Reset", "category": "Network",
     "why": "Load balancers, proxies, and cloud NAT gateways reset idle or mid-flight connections "
            "far more often than teams expect.",
     "method": "Forcibly reset TCP connections mid-request between two services.",
     "hypothesis": "Clients detect the reset and retry the request safely (idempotently) rather "
                   "than silently losing data or double-submitting a non-idempotent write.",
     "blast_radius": "A single connection pool or service pair.",
     "abort_if": "Non-idempotent operations get duplicated (e.g. a payment charged twice).",
     "metrics": "Retry count, duplicate-operation count, connection pool churn.",
     "reference": "Gremlin (Network attacks)"},

    # -- Resource --
    {"id": "CH-07", "name": "CPU Stress", "category": "Resource",
     "why": "CPU saturation is one of the most common real-world causes of latency spikes and "
            "timeouts, especially under traffic surges or a runaway background job.",
     "method": "Pin CPU usage on a host/container to 80-100% for a sustained period.",
     "hypothesis": "Autoscaling/load-shedding kicks in and user-facing latency stays within SLA, "
                   "or the system sheds load gracefully instead of falling over entirely.",
     "blast_radius": "One instance or a canary node behind the load balancer.",
     "abort_if": "Health checks fail and the instance isn't removed from rotation automatically.",
     "metrics": "CPU%, request latency, autoscaling trigger time, error rate.",
     "reference": "Gremlin (Resource attacks); Chaos Mesh StressChaos"},
    {"id": "CH-08", "name": "Memory Stress / Exhaustion", "category": "Resource",
     "why": "Memory leaks and unbounded caches are a leading cause of slow, hard-to-diagnose "
            "production incidents that build up over hours or days.",
     "method": "Consume available memory on a host/container until it approaches its limit.",
     "hypothesis": "The process is OOM-killed and restarted cleanly (or sheds cache/load) rather "
                   "than degrading silently or corrupting in-memory state.",
     "blast_radius": "One instance, ideally one already flagged for replacement.",
     "abort_if": "The OOM condition takes down healthy sibling processes on the same host.",
     "metrics": "Memory%, OOM-kill count, restart time, error rate during recovery.",
     "reference": "Gremlin (Resource attacks); Chaos Mesh StressChaos"},
    {"id": "CH-09", "name": "Disk I/O Stress", "category": "Resource",
     "why": "Noisy neighbors, log flooding, or a runaway batch job can saturate disk I/O and stall "
            "everything sharing that volume.",
     "method": "Saturate disk read/write throughput on a host for a sustained period.",
     "hypothesis": "Writes queue and slow down predictably rather than the process crashing or "
                   "silently dropping data.",
     "blast_radius": "One instance/volume, non-critical if possible.",
     "abort_if": "Data loss or silent write failures are observed.",
     "metrics": "Disk queue depth, write latency, error/data-loss count.",
     "reference": "Chaos Mesh IOChaos"},
    {"id": "CH-10", "name": "Disk Fill (Out of Space)", "category": "Resource",
     "why": "Full disks are a classic \"boring but deadly\" failure mode - logs, temp files, or "
            "core dumps can quietly fill a volume until everything writing to it fails.",
     "method": "Fill a disk/volume to capacity (or to a set threshold) in a controlled test "
               "environment.",
     "hypothesis": "The system detects low disk space, alerts, and fails closed/gracefully "
                   "instead of corrupting data or hanging indefinitely.",
     "blast_radius": "A scratch/test volume only - never a production data volume.",
     "abort_if": "Any risk of corrupting real data; stop immediately if this is not a disposable "
                "volume.",
     "metrics": "Free disk %, write error rate, alert firing time.",
     "reference": "Chaos Mesh IOChaos"},
    {"id": "CH-11", "name": "Process/Thread/FD Exhaustion", "category": "Resource",
     "why": "Thread pools, file descriptors, and connection pools all have hard limits that are "
            "rarely tested until an incident hits them.",
     "method": "Exhaust the thread pool, open file descriptor limit, or connection pool of a "
               "service.",
     "hypothesis": "New requests are queued or rejected with a clear error (e.g. 503) instead of "
                   "the process hanging or crashing outright.",
     "blast_radius": "One instance/pool.",
     "abort_if": "The exhaustion cascades to unrelated pools/services on the same host.",
     "metrics": "Pool utilization %, rejection rate, recovery time after load drops.",
     "reference": "Gremlin (Resource attacks)"},

    # -- State / Infrastructure --
    {"id": "CH-12", "name": "Instance/Pod Termination", "category": "State",
     "why": "The original Chaos Monkey experiment - instances and pods die unexpectedly in "
            "production all the time (spot reclaim, hardware failure, OOM-kills, bad deploys).",
     "method": "Randomly terminate a running instance or pod that's part of a load-balanced group.",
     "hypothesis": "Traffic is rerouted to healthy instances with no user-visible errors, and a "
                   "replacement is provisioned automatically.",
     "blast_radius": "One instance/pod out of a redundant group; never the last healthy one.",
     "abort_if": "The group drops below its minimum healthy count or user errors spike.",
     "metrics": "Error rate during failover, time-to-replace, requests dropped.",
     "reference": "Netflix Chaos Monkey / Simian Army; Chaos Mesh PodChaos"},
    {"id": "CH-13", "name": "Availability Zone / Region Failure", "category": "State",
     "why": "Whole-AZ and whole-region outages happen to every major cloud provider periodically, "
            "and are one of the highest-impact, lowest-frequency risks teams under-test.",
     "method": "Simulate an entire AZ or region becoming unreachable (block all traffic to/from "
               "it).",
     "hypothesis": "Traffic fails over to the remaining AZs/region within the target RTO, with an "
                   "acceptable (documented) level of user impact.",
     "blast_radius": "Run in a game-day/staging environment first; production only with a very "
                     "well-rehearsed runbook.",
     "abort_if": "Failover doesn't complete within the target RTO or causes data loss.",
     "metrics": "RTO actually achieved, error rate during failover, data loss/replication lag.",
     "reference": "Netflix Chaos Kong; AWS Fault Injection Simulator"},
    {"id": "CH-14", "name": "Dependency/Service Outage", "category": "State",
     "why": "Almost every incident retro includes \"a downstream dependency we don't own went "
            "down\" - this tests whether that's a minor blip or a full outage for you.",
     "method": "Take a downstream dependency (internal service or third-party API) completely "
               "offline for the test.",
     "hypothesis": "The system degrades gracefully (cached/default data, a clear error, or a "
                   "feature flag disables the dependent feature) rather than failing the whole "
                   "request.",
     "blast_radius": "One dependency, ideally one with a documented fallback already.",
     "abort_if": "The outage cascades to features that shouldn't depend on that service at all.",
     "metrics": "Fallback activation rate, error rate, feature-flag toggle time.",
     "reference": "Principles of Chaos Engineering"},
    {"id": "CH-15", "name": "Clock Skew", "category": "State",
     "why": "Time-based logic (token expiry, TLS validation, distributed locks, cron schedules) "
            "quietly assumes clocks are in sync - they often aren't.",
     "method": "Shift the system clock on a node forward or backward by minutes/hours.",
     "hypothesis": "Time-sensitive logic (auth tokens, locks, certificate checks) fails safely "
                   "rather than granting invalid access or silently corrupting ordering.",
     "blast_radius": "One node in a non-critical role.",
     "abort_if": "Any sign of an authorization bypass or data ordering corruption.",
     "metrics": "Auth failure rate, lock contention errors, clock-sync alert firing.",
     "reference": "Chaos Mesh TimeChaos"},
    {"id": "CH-16", "name": "Certificate Expiry", "category": "State",
     "why": "Expired TLS certificates are a recurring, entirely preventable cause of full-site "
            "outages - this verifies your monitoring/renewal actually works before it's real.",
     "method": "Deploy an expired or soon-to-expire certificate to a non-critical endpoint in a "
               "test environment.",
     "hypothesis": "Monitoring alerts well before expiry, and any accidental expiry fails with a "
                   "clear, actionable error rather than a silent connection failure.",
     "blast_radius": "A staging endpoint only.",
     "abort_if": "This should never be run against a production certificate.",
     "metrics": "Days-to-expiry alert lead time, client error clarity.",
     "reference": "Common industry post-incident-review finding"},
    {"id": "CH-17", "name": "Configuration Injection Error", "category": "State",
     "why": "Bad config pushes (a typo'd feature flag, a wrong connection string) cause a large "
            "share of real production incidents - often more than code bugs do.",
     "method": "Push a deliberately invalid or contradictory configuration value to a canary "
               "instance.",
     "hypothesis": "Config validation rejects the bad value before rollout, or the bad rollout is "
                   "detected and auto-rolled-back quickly.",
     "blast_radius": "A single canary instance/percentage of traffic.",
     "abort_if": "The bad config reaches 100% of traffic before being caught.",
     "metrics": "Validation catch rate, time-to-rollback, canary error rate.",
     "reference": "Common SRE practice (progressive delivery / canary analysis)"},

    # -- Application --
    {"id": "CH-18", "name": "Dependency Timeout (Hung Call)", "category": "Application",
     "why": "A dependency that hangs (rather than erroring immediately) is worse than one that "
            "fails fast - it ties up threads/connections until the whole caller falls over.",
     "method": "Force a downstream call to hang well past its configured timeout.",
     "hypothesis": "The caller's own timeout fires and releases the thread/connection; it doesn't "
                   "wait indefinitely.",
     "blast_radius": "One dependency call path.",
     "abort_if": "Threads/connections are exhausted before the timeout fires (i.e. no timeout is "
                "actually configured).",
     "metrics": "Timeout enforcement rate, thread pool utilization, recovery time.",
     "reference": "Principles of Chaos Engineering; Netflix Hystrix design goals"},
    {"id": "CH-19", "name": "Cascading Failure / Retry Storm", "category": "Application",
     "why": "Naive retries without backoff/jitter are one of the most common ways a small blip "
            "turns into a full outage (the retries themselves overwhelm the recovering service).",
     "method": "Cause a dependency to fail intermittently and observe retry behavior across all "
               "callers at once.",
     "hypothesis": "Retries use exponential backoff with jitter and a circuit breaker, so the "
                   "recovering dependency isn't immediately re-overwhelmed.",
     "blast_radius": "One dependency under controlled, reversible failure.",
     "abort_if": "Retry volume keeps the dependency down even after the injected failure stops.",
     "metrics": "Retry rate over time, circuit-breaker trip/reset events, recovery time.",
     "reference": "Principles of Chaos Engineering; Netflix Hystrix / resilience4j patterns"},
    {"id": "CH-20", "name": "Rate Limiting / Throttling Response", "category": "Application",
     "why": "Every system eventually gets more traffic than it can handle - how it behaves at "
            "that point (graceful 429s vs. falling over) determines whether it's a non-event or "
            "an outage.",
     "method": "Drive request volume past a service's configured rate limit.",
     "hypothesis": "Excess requests receive a clear 429/Retry-After response and clients back off, "
                   "rather than the service degrading for everyone.",
     "blast_radius": "A single endpoint, using synthetic/test traffic only.",
     "abort_if": "Legitimate traffic is throttled disproportionately or the service itself "
                "degrades rather than just the excess requests.",
     "metrics": "429 rate, Retry-After compliance, latency for traffic under the limit.",
     "reference": "Common industry practice (API gateway rate limiting)"},

    # -- Data (cache/database/queue - the "unknown unknowns" that most post-incident reviews
    # trace back to, but that teams rarely game-day on purpose) --
    {"id": "CH-21", "name": "Cache Stampede", "category": "Data",
     "why": "When a hot cache key expires (or the cache is flushed/restarted), every waiting "
            "request can hit the database at once - a completely healthy database can fall over "
            "in seconds from this alone.",
     "method": "Expire or evict a hot cache key/segment under sustained load and observe what "
               "happens downstream.",
     "hypothesis": "Request coalescing/locking (or a soft-TTL + background refresh) prevents a "
                   "thundering herd from all missing the cache at once.",
     "blast_radius": "One cache key/segment, non-critical if possible.",
     "abort_if": "The database itself starts timing out for unrelated queries.",
     "metrics": "DB connection pool saturation, cache miss rate, downstream latency spike.",
     "reference": "Common SRE practice (cache stampede / dogpile effect)"},
    {"id": "CH-22", "name": "Database Failover / Replica Promotion", "category": "Data",
     "why": "Automated failover is tested in isolation constantly, but rarely under real write "
            "traffic - that's exactly when subtle data-loss or split-brain bugs show up.",
     "method": "Fail the primary database node under live write traffic and let the automated "
               "failover promote a replica.",
     "hypothesis": "Failover completes within the target RTO with no acknowledged writes lost, "
                   "and the app reconnects to the new primary without manual intervention.",
     "blast_radius": "A staging cluster first; production only with a well-rehearsed runbook and "
                     "a maintenance window.",
     "abort_if": "Any acknowledged write is lost, or the app doesn't reconnect automatically.",
     "metrics": "Failover time (RTO), replication lag at promotion, write error rate during the cut.",
     "reference": "Common SRE practice (database HA game days)"},
    {"id": "CH-23", "name": "Message Queue / Broker Outage", "category": "Data",
     "why": "Async architectures assume the queue is always there - when Kafka/RabbitMQ/SQS "
            "itself is unavailable, whether producers buffer, drop, or crash is rarely verified.",
     "method": "Take the message broker offline (or block network access to it) while producers "
               "and consumers are active.",
     "hypothesis": "Producers buffer/retry without crashing or silently dropping messages, and "
                   "consumers resume cleanly from the correct offset once the broker returns.",
     "blast_radius": "A non-critical topic/queue in a staging environment.",
     "abort_if": "Messages are silently lost, or producers crash instead of degrading gracefully.",
     "metrics": "Producer error/buffer rate, consumer lag after recovery, message loss count.",
     "reference": "Common SRE practice (event-driven architecture resilience testing)"},
    {"id": "CH-24", "name": "Poison Message / Backpressure", "category": "Data",
     "why": "A single malformed message that a consumer can never successfully process can jam an "
            "entire queue behind it if there's no dead-letter handling.",
     "method": "Inject a deliberately malformed/unprocessable message into a queue the consumer "
               "reads from.",
     "hypothesis": "After a bounded number of retries, the message is routed to a dead-letter "
                   "queue and processing continues for everything behind it.",
     "blast_radius": "One test queue, with monitoring on the dead-letter queue.",
     "abort_if": "The consumer retries forever and blocks all other messages.",
     "metrics": "Dead-letter routing time, queue depth over time, consumer throughput.",
     "reference": "Common SRE practice (queue backpressure / DLQ testing)"},
    {"id": "CH-25", "name": "Backup/Restore Validation", "category": "Data",
     "why": "The single most common finding in real post-incident reviews: backups existed, but "
            "nobody had ever actually tried restoring one, and the restore didn't work.",
     "method": "Take a recent production backup and actually restore it into an isolated "
               "environment, then verify the data and that dependent services can start against it.",
     "hypothesis": "The restore completes within your target RTO and the restored data passes a "
                   "basic integrity/consistency check.",
     "blast_radius": "An isolated restore environment - never restore over live production data.",
     "abort_if": "N/A - this experiment only ever writes to a disposable environment.",
     "metrics": "Restore time (RTO), data integrity check pass/fail, restored data's actual age (RPO).",
     "reference": "Common SRE / disaster-recovery practice (\"untested backups don't count\")"},

    # -- Deployment (release/rollback/config-management failures - these cause a disproportionate
    # share of real incidents relative to how little teams test them on purpose) --
    {"id": "CH-26", "name": "Bad Deployment / Automated Rollback Failure", "category": "Deployment",
     "why": "Nearly every major outage retro includes a deploy that should have been caught and "
            "rolled back automatically, but wasn't - this tests whether that safety net actually works.",
     "method": "Deploy a build with a deliberately broken health check (or an obvious runtime "
               "error) to a canary/percentage of traffic.",
     "hypothesis": "Automated canary analysis detects the regression and rolls back within your "
                   "target time, before it reaches full traffic.",
     "blast_radius": "The smallest canary percentage your pipeline supports.",
     "abort_if": "The bad build reaches 100% of traffic before being caught.",
     "metrics": "Time-to-detect, time-to-rollback, canary error rate vs. baseline.",
     "reference": "Common SRE practice (progressive delivery / canary analysis)"},
    {"id": "CH-27", "name": "Secrets/Credential Rotation Failure", "category": "Deployment",
     "why": "Rotating an API key or database password is one of the highest-blast-radius routine "
            "operations a team performs, and it's rarely rehearsed as a chaos experiment.",
     "method": "Rotate a non-critical credential (API key, DB password) and observe whether every "
               "dependent service picks up the new value without downtime.",
     "hypothesis": "All services refresh the credential (via a secrets manager/reload mechanism) "
                   "without dropped requests or a restart-induced outage.",
     "blast_radius": "A single non-critical credential, with the old value kept valid briefly as "
                     "a safety net.",
     "abort_if": "Any service fails closed and stays down after the rotation instead of picking "
                "up the new credential.",
     "metrics": "Auth failure rate during rotation, time for all services to pick up the new value.",
     "reference": "Common SRE practice (secrets management game days)"},
    {"id": "CH-28", "name": "Feature Flag Kill Switch", "category": "Deployment",
     "why": "Feature flags are the fastest real mitigation lever in most incidents - if flipping "
            "one off doesn't actually clean up state/connections, it's not the safety net people "
            "think it is.",
     "method": "Flip a feature flag off while the feature is under active load, then flip it back "
               "on shortly after.",
     "hypothesis": "The feature's code path disables cleanly with no leaked connections/threads, "
                   "and other features are unaffected; re-enabling it recovers cleanly too.",
     "blast_radius": "One feature flag, ideally one already wired to a kill switch runbook.",
     "abort_if": "Toggling the flag causes errors in unrelated features.",
     "metrics": "Error rate immediately after toggle, resource cleanup (connections/threads), "
               "recovery time on re-enable.",
     "reference": "Common SRE practice (feature-flag-based incident mitigation)"},
    {"id": "CH-29", "name": "Container/Image Pull Failure", "category": "Deployment",
     "why": "A container registry outage during a scale-out event (traffic spike, autoscaling, or "
            "a rolling restart) can silently prevent new capacity from ever coming online.",
     "method": "Block access to the container registry while triggering a scale-out or rolling "
               "deploy.",
     "hypothesis": "Existing instances keep serving traffic; new instances fail their readiness "
                   "check cleanly (never join the load balancer half-started) and alert rather "
                   "than silently stalling.",
     "blast_radius": "A non-critical service's scale-out event in staging.",
     "abort_if": "Traffic is routed to instances that never finished starting.",
     "metrics": "Time-to-alert, count of instances stuck pending, existing-instance error rate.",
     "reference": "Common SRE practice (Kubernetes/container registry resilience)"},

    # -- one more Network and one more Application scenario, rounding out the set --
    {"id": "CH-30", "name": "Load Balancer Misconfiguration", "category": "Network",
     "why": "A single bad routing rule or weight change at the load balancer can send all traffic "
            "to one (possibly unhealthy) node - and it's the load balancer itself people forget "
            "to chaos-test, since it's usually seen as \"someone else's infrastructure.\"",
     "method": "Push a deliberately skewed routing weight or an incorrect health-check path to a "
               "load balancer/ingress in a test environment.",
     "hypothesis": "Health checks detect the unhealthy/overloaded node and eject it from rotation "
                   "before user-facing errors spike meaningfully.",
     "blast_radius": "A test/staging load balancer, or a small % of production traffic with an "
                     "immediate revert ready.",
     "abort_if": "User-facing error rate rises before the misconfiguration is caught.",
     "metrics": "Time-to-detect, error rate during the misconfiguration window, requests sent to "
               "the bad node.",
     "reference": "Common SRE practice (load balancer / ingress resilience)"},
    {"id": "CH-31", "name": "Idempotency Key Collision / Duplicate Request", "category": "Application",
     "why": "Clients retry on timeout constantly (mobile networks, flaky wifi, load balancer "
            "failover) - if a non-idempotent operation isn't protected, a retry becomes a "
            "duplicate charge, duplicate order, or duplicate email.",
     "method": "Send the exact same non-idempotent request (e.g. \"create order\", \"charge card\") "
               "twice in quick succession, simulating a client retry after a dropped response.",
     "hypothesis": "An idempotency key (or equivalent dedup logic) ensures the second request "
                   "returns the original result instead of performing the action again.",
     "blast_radius": "A single non-critical write endpoint in a test environment.",
     "abort_if": "The operation is performed twice (e.g. a real duplicate charge).",
     "metrics": "Duplicate-operation count, response consistency between the two calls.",
     "reference": "Common industry practice (idempotency keys for payment/order APIs)"},

    # -- more Network --
    {"id": "CH-32", "name": "TLS/SSL Handshake Failure", "category": "Network",
     "why": "Certificate/cipher-suite mismatches and handshake timeouts are a common, easy-to-miss "
            "cause of intermittent connection failures that look like a network blip until someone "
            "digs into the TLS layer specifically.",
     "method": "Force TLS handshake failures (bad cipher offer, timeout mid-handshake) between two "
               "services or at the edge.",
     "hypothesis": "Clients surface a clear, actionable connection error and retry/fail over rather "
                   "than hanging or retrying indefinitely.",
     "blast_radius": "A single non-critical service-to-service connection in a test environment.",
     "abort_if": "Connections hang instead of failing fast, or the failure isn't visible in logs/metrics.",
     "metrics": "Handshake failure rate, time-to-fail, retry/backoff behavior.",
     "reference": "Common SRE practice (TLS resilience testing)"},
    {"id": "CH-33", "name": "Service Mesh Sidecar Crash", "category": "Network",
     "why": "In a service-mesh architecture (Istio/Envoy/Linkerd), the sidecar proxy is a single "
            "point of failure for its pod - if it crashes, the app container may look healthy while "
            "unable to reach anything.",
     "method": "Kill the sidecar proxy process in a pod while the app container keeps running.",
     "hypothesis": "The pod is detected as unhealthy and ejected from rotation quickly, rather than "
                   "silently failing every request it receives.",
     "blast_radius": "A single pod/instance in a non-critical service.",
     "abort_if": "Traffic keeps being routed to the pod after the sidecar dies.",
     "metrics": "Time-to-detect, error rate from the affected pod, readiness-probe behavior.",
     "reference": "Chaos Mesh PodChaos (container-kill); common service-mesh SRE practice"},
    {"id": "CH-34", "name": "CDN / Edge PoP Outage", "category": "Network",
     "why": "Teams game-day their origin infrastructure constantly but rarely test what happens "
            "when the CDN/edge layer in front of it degrades or drops a point of presence.",
     "method": "Simulate a CDN edge location outage or forced origin fallback for a region.",
     "hypothesis": "Traffic fails over to another edge/PoP (or the origin directly) within an "
                   "acceptable latency increase, without a full regional outage for users.",
     "blast_radius": "A single edge PoP/region, off-peak, with the CDN provider's support looped in "
                     "if it's a real (not simulated-only) test.",
     "abort_if": "Users in the affected region see hard failures instead of a latency increase.",
     "metrics": "Origin traffic spike, cache hit ratio, regional latency/error rate.",
     "reference": "Common CDN/edge resilience practice"},
    {"id": "CH-35", "name": "Cross-Region / Private Link Failure", "category": "Network",
     "why": "Private connectivity between regions or to on-prem (VPN, Direct Connect, private "
            "peering) is often a single logical link in practice, however redundant it looks on "
            "paper.",
     "method": "Sever or degrade the private link/VPN connection between two regions or between "
               "cloud and on-prem.",
     "hypothesis": "Traffic fails over to a backup path/region, or fails closed with a clear alert, "
                   "rather than silently timing out for an extended period.",
     "blast_radius": "A non-critical cross-region dependency in a test environment.",
     "abort_if": "Failover doesn't happen within the expected time, or data is written inconsistently "
                "on both sides during the split.",
     "metrics": "Failover time, request error rate during the outage, data consistency after healing.",
     "reference": "Common multi-region SRE practice"},
    {"id": "CH-36", "name": "Load Balancer Health-Check Flapping", "category": "Network",
     "why": "A health check that's too sensitive (or too slow) causes a load balancer to rapidly "
            "add/remove healthy instances from rotation, which looks like an outage even though "
            "nothing is actually broken.",
     "method": "Introduce an intermittently-slow or intermittently-failing health-check endpoint on "
               "one instance.",
     "hypothesis": "The load balancer's flap-damping/threshold settings prevent rapid in/out "
                   "rotation churn from affecting overall error rate.",
     "blast_radius": "A single instance behind a test/staging load balancer.",
     "abort_if": "Overall error rate rises due to rotation churn, or capacity drops below safe levels.",
     "metrics": "In/out rotation event count, overall error rate, effective capacity over time.",
     "reference": "Common load-balancer/ingress SRE practice"},
    {"id": "CH-37", "name": "Service Discovery Registry Outage", "category": "Network",
     "why": "Service discovery systems (Consul/etcd/Eureka/Zookeeper) sit underneath almost every "
            "service-to-service call - if the registry itself goes down, services can't find each "
            "other even though every individual service is healthy.",
     "method": "Make the service-discovery registry unavailable while services are running normally.",
     "hypothesis": "Services keep using their last-known-good set of endpoints (cached) for a "
                   "bounded period, rather than immediately failing all downstream calls.",
     "blast_radius": "A non-critical namespace/registry in a test environment.",
     "abort_if": "All service-to-service traffic fails immediately with no cached fallback.",
     "metrics": "Time-to-impact, cache TTL effectiveness, error rate during the outage.",
     "reference": "Common SRE practice (service discovery resilience)"},
    {"id": "CH-38", "name": "IPv6/Dual-Stack Resolution Failure", "category": "Network",
     "why": "Dual-stack (IPv4+IPv6) environments can silently prefer a broken address family, "
            "adding multi-second connection delays that are easy to miss in IPv4-only test "
            "environments.",
     "method": "Break IPv6 connectivity (or IPv4, whichever is secondary) while leaving DNS "
               "returning both address types.",
     "hypothesis": "The client's happy-eyeballs/fallback logic connects via the working address "
                   "family within a short delay (well under a second), not multiple seconds.",
     "blast_radius": "A single test client/environment.",
     "abort_if": "Connection times consistently exceed a few seconds due to exhausting the broken "
                "address family first.",
     "metrics": "Connection establishment time, address-family fallback rate.",
     "reference": "Common dual-stack networking practice (RFC 8305 Happy Eyeballs)"},

    # -- more Resource --
    {"id": "CH-39", "name": "GPU/Accelerator Exhaustion", "category": "Resource",
     "why": "ML-serving and GPU-accelerated workloads fail very differently under resource pressure "
            "than CPU-bound services, and this failure mode is rarely game-dayed.",
     "method": "Saturate GPU memory/compute on an inference or training node while requests keep "
               "arriving.",
     "hypothesis": "Requests queue and shed load (with a clear error) rather than crashing the "
                   "process or returning corrupted/partial results.",
     "blast_radius": "A single non-critical GPU node/instance.",
     "abort_if": "Requests return silently-wrong results instead of failing visibly.",
     "metrics": "GPU memory/utilization, request queue depth, error vs. silent-corruption rate.",
     "reference": "Common ML-infrastructure SRE practice"},
    {"id": "CH-40", "name": "Network Interface Card (NIC) Saturation", "category": "Resource",
     "why": "A single saturated NIC can throttle every service on a host at once, which looks like "
            "a distributed outage when it's actually one piece of physical/virtual hardware.",
     "method": "Saturate the network interface of a host running multiple co-located services.",
     "hypothesis": "Backpressure/QoS policies prevent one saturated NIC from starving all traffic "
                   "equally - critical traffic is prioritized.",
     "blast_radius": "A single host in a test environment.",
     "abort_if": "Critical traffic is starved as badly as best-effort traffic.",
     "metrics": "Per-service throughput during saturation, QoS/priority queue effectiveness.",
     "reference": "Gremlin (Resource attacks); common SRE practice"},
    {"id": "CH-41", "name": "Container CPU Throttling (cgroup limits)", "category": "Resource",
     "why": "A container hitting its CPU quota gets throttled by the kernel even though the host "
            "has spare capacity - this shows up as latency spikes that don't correlate with host "
            "CPU usage, confusing on-call engineers.",
     "method": "Set a container's CPU limit low relative to its workload and drive it to sustained "
               "high usage.",
     "hypothesis": "The service degrades gracefully (higher latency, autoscaling triggers) rather "
                   "than failing outright, and the throttling is visible in metrics/alerts.",
     "blast_radius": "A single container/pod in a non-critical service.",
     "abort_if": "Throttling isn't visible in any dashboard/alert (a genuine observability gap).",
     "metrics": "CPU throttled-time metric, request latency, autoscaling trigger time.",
     "reference": "Common Kubernetes/container SRE practice (cgroup CPU throttling)"},
    {"id": "CH-42", "name": "Noisy Neighbor (Co-Tenant Contention)", "category": "Resource",
     "why": "On shared infrastructure (multi-tenant clusters, shared hosts), one tenant's resource "
            "spike can degrade another's performance with no obvious cause on the victim's own "
            "dashboards.",
     "method": "Run a resource-heavy workload on a shared host/cluster alongside the target service.",
     "hypothesis": "Resource quotas/isolation (cgroups, bulkheads) keep the target service's "
                   "performance within its SLA despite the noisy neighbor.",
     "blast_radius": "A single shared test cluster/host.",
     "abort_if": "The target service's performance degrades outside its SLA due to the neighbor.",
     "metrics": "Target service latency/throughput, resource quota enforcement, host-level metrics.",
     "reference": "Common multi-tenant infrastructure SRE practice"},
    {"id": "CH-43", "name": "Ephemeral Port Exhaustion", "category": "Resource",
     "why": "Services that open many short-lived outbound connections can exhaust the local "
            "ephemeral port range under load, causing new connections to fail even though the "
            "target service is completely healthy.",
     "method": "Drive a high rate of short-lived outbound connections from a single host/instance "
               "until the ephemeral port range is exhausted.",
     "hypothesis": "Connection pooling/reuse prevents port exhaustion under normal load; if it does "
                   "occur, the failure is a clear, loggable connection error.",
     "blast_radius": "A single instance in a test environment.",
     "abort_if": "The failure mode is silent (dropped requests with no error logged).",
     "metrics": "Ephemeral port usage, connection error rate, connection reuse rate.",
     "reference": "Common SRE practice (TCP/IP resource exhaustion)"},
    {"id": "CH-44", "name": "Swap Thrashing", "category": "Resource",
     "why": "Under memory pressure, a host that starts swapping can slow to a crawl well before it "
            "actually runs out of memory - this is a distinct and often worse failure mode than a "
            "clean out-of-memory kill.",
     "method": "Apply sustained memory pressure to a host with swap enabled, just below the OOM "
               "threshold.",
     "hypothesis": "Memory limits/alerts trigger before swap thrashing degrades latency "
                   "significantly, or swap is disabled and the process is OOM-killed cleanly "
                   "instead.",
     "blast_radius": "A single non-critical host in a test environment.",
     "abort_if": "Latency degrades severely with no corresponding alert firing.",
     "metrics": "Swap usage, page fault rate, request latency during the pressure window.",
     "reference": "Common SRE practice (memory pressure / swap resilience)"},
    {"id": "CH-45", "name": "Garbage Collection Pause Storm", "category": "Resource",
     "why": "Managed-runtime services (JVM, .NET, Go) can suffer stop-the-world GC pauses under "
            "memory/allocation pressure that freeze request processing for seconds at a time - a "
            "failure mode invisible to infrastructure-level monitoring.",
     "method": "Drive high allocation-rate load against a managed-runtime service to trigger "
               "frequent/long GC pauses.",
     "hypothesis": "GC pause duration/frequency stays within a bound that doesn't breach the "
                   "service's latency SLA, or the service sheds load before pauses get severe.",
     "blast_radius": "A single non-critical instance in a test environment.",
     "abort_if": "GC pauses cause client-visible timeouts with no corresponding alert.",
     "metrics": "GC pause duration/frequency, p99 latency, heap utilization.",
     "reference": "Common JVM/.NET/Go runtime SRE practice"},

    # -- more State --
    {"id": "CH-46", "name": "Leader Election Flapping", "category": "State",
     "why": "Consensus systems (Raft/etcd/Zookeeper-backed leader election) can flap under network "
            "jitter, causing repeated brief periods with no leader - or worse, two leaders - if the "
            "flap-damping isn't tuned correctly.",
     "method": "Introduce brief, repeated network jitter between nodes participating in leader "
               "election.",
     "hypothesis": "Leader election settles within an acceptable time and never produces two "
                   "simultaneous leaders, even under repeated flapping.",
     "blast_radius": "A non-production consensus cluster, or a canary subset of nodes.",
     "abort_if": "Two leaders are ever active simultaneously (split-brain), or election never settles.",
     "metrics": "Leader election time, leader-change count, dual-leader detection.",
     "reference": "Principles of Chaos Engineering; common Raft/etcd/Zookeeper SRE practice"},
    {"id": "CH-47", "name": "Split Data Center Failover (Active-Active)", "category": "State",
     "why": "Active-active multi-datacenter setups promise seamless failover, but the failback path "
            "(re-merging after a split) is where inconsistencies actually surface, and it's tested "
            "far less often than the initial failover.",
     "method": "Split two active-active data centers, let them diverge briefly under independent "
               "writes, then heal the split and observe reconciliation.",
     "hypothesis": "Conflicting writes are reconciled per a documented, deterministic policy (e.g. "
                   "last-write-wins with clear semantics), not silently dropped or duplicated.",
     "blast_radius": "A non-production active-active pair, smallest useful dataset.",
     "abort_if": "Data is silently lost or duplicated during reconciliation.",
     "metrics": "Conflict count, reconciliation time, data-loss/duplication count.",
     "reference": "Common multi-datacenter active-active SRE practice"},
    {"id": "CH-48", "name": "Session/Sticky-Routing Loss", "category": "State",
     "why": "Load balancer reshuffling (deploys, scale events, config changes) can silently break "
            "sticky sessions, logging users out or losing in-progress state without any error "
            "being raised.",
     "method": "Force a load balancer to reshuffle routing (e.g. via a rolling restart) while "
               "sessions are active.",
     "hypothesis": "Session state is externalized (not host-local) so users aren't logged out or "
                   "lose state when routing changes.",
     "blast_radius": "A single non-critical service with active test sessions.",
     "abort_if": "Users are silently logged out or lose in-progress state without any visible cause.",
     "metrics": "Session-loss rate, re-authentication rate, user-visible error rate.",
     "reference": "Common load-balancer/session-management SRE practice"},
    {"id": "CH-49", "name": "Stale Cache Read After Write", "category": "State",
     "why": "Cache invalidation is famously one of the two hard problems in computer science - a "
            "failed or delayed invalidation means users see stale data right after they change it, "
            "which erodes trust fast.",
     "method": "Write new data, then deliberately delay or drop the corresponding cache "
               "invalidation, and read the value back.",
     "hypothesis": "Either the invalidation is retried/guaranteed (eventually consistent within a "
                   "bounded, documented window), or reads are routed around a known-stale cache.",
     "blast_radius": "A single non-critical cache key/namespace in a test environment.",
     "abort_if": "Staleness persists indefinitely with no retry/expiry mechanism.",
     "metrics": "Staleness window duration, invalidation retry success rate, stale-read count.",
     "reference": "Common caching/SRE practice"},
    {"id": "CH-50", "name": "Zombie Process / Orphaned Distributed Lock", "category": "State",
     "why": "A process that crashes while holding a distributed lock (without releasing it) can "
            "block every other consumer indefinitely if the lock has no expiry/heartbeat.",
     "method": "Kill a process mid-operation while it holds a distributed lock, without letting it "
               "release cleanly.",
     "hypothesis": "The lock has a TTL/heartbeat and is automatically released/reclaimed within a "
                   "bounded time, unblocking other consumers.",
     "blast_radius": "A single non-critical lock/resource in a test environment.",
     "abort_if": "The lock is never released, permanently blocking other consumers.",
     "metrics": "Lock hold time after the crash, time-to-reclaim, blocked-consumer count.",
     "reference": "Common distributed-locking SRE practice (e.g. Redlock TTL design)"},
    {"id": "CH-51", "name": "Schema Drift Between Services", "category": "State",
     "why": "A partial rollout can leave services expecting different versions of a shared data "
            "contract/schema at the same time - a failure mode that only shows up mid-deploy, not "
            "in either the old or new steady state.",
     "method": "Deploy a schema/contract change to one service while its callers/callees still run "
               "the previous version, and hold that mixed state for a while.",
     "hypothesis": "The contract is backward/forward compatible for the duration of the rollout - no "
                   "requests fail solely due to version skew.",
     "blast_radius": "A single non-critical service pair, in a test/staging rollout.",
     "abort_if": "Requests fail due to schema mismatch during the mixed-version window.",
     "metrics": "Error rate during mixed-version window, schema-validation failure count.",
     "reference": "Common practice (backward/forward-compatible contract testing)"},
    {"id": "CH-52", "name": "Time-Series/Event Ordering Violation", "category": "State",
     "why": "Distributed event/message systems don't guarantee strict global ordering by default - "
            "systems that silently assume ordered delivery break in subtle, hard-to-reproduce ways.",
     "method": "Deliver a sequence of events out of order (or with duplicates) to a consumer that "
               "processes an event stream.",
     "hypothesis": "The consumer handles out-of-order/duplicate events correctly (e.g. via "
                   "versioning/sequencing), producing the same final state regardless of delivery "
                   "order.",
     "blast_radius": "A single non-critical event stream/topic in a test environment.",
     "abort_if": "Final state differs depending on delivery order (a correctness bug, not just a "
                "chaos finding).",
     "metrics": "Final-state consistency across reorderings, duplicate-handling correctness.",
     "reference": "Common event-driven-architecture SRE/testing practice"},

    # -- more Application --
    {"id": "CH-53", "name": "Circuit Breaker Misconfiguration", "category": "Application",
     "why": "A circuit breaker that never opens provides no protection at all; one that never "
            "closes again keeps a healthy dependency permanently marked down - both are common "
            "misconfigurations that only surface under real failure conditions.",
     "method": "Fail a dependency long enough that the circuit breaker should open, then recover it "
               "and observe whether the breaker closes again.",
     "hypothesis": "The breaker opens promptly on sustained failure and closes again (via "
                   "half-open probing) once the dependency recovers.",
     "blast_radius": "A single non-critical dependency call in a test environment.",
     "abort_if": "The breaker never opens (cascading failure) or never closes (permanent false "
                "outage).",
     "metrics": "Time-to-open, time-to-close, request success rate during the half-open phase.",
     "reference": "Principles of Chaos Engineering; common circuit-breaker practice (Hystrix/resilience4j)"},
    {"id": "CH-54", "name": "Thundering Herd on Cache Miss", "category": "Application",
     "why": "When a popular cache key expires, every concurrent request can miss the cache "
            "simultaneously and hit the origin/database at once - a self-inflicted spike that can "
            "look like an external attack.",
     "method": "Expire a hot cache key under sustained concurrent read load and observe origin "
               "traffic.",
     "hypothesis": "A request-coalescing/locking mechanism ensures only one request repopulates the "
                   "cache while others wait, rather than all of them hitting the origin.",
     "blast_radius": "A single non-critical hot key in a test environment.",
     "abort_if": "The origin/database receives a traffic spike proportional to concurrent readers.",
     "metrics": "Origin request count on cache-miss, cache repopulation time, origin latency spike.",
     "reference": "Common caching SRE practice (cache stampede protection / request coalescing)"},
    {"id": "CH-55", "name": "Unbounded Queue Growth", "category": "Application",
     "why": "If a producer can outrun its consumer indefinitely with no backpressure, a queue grows "
            "without bound until it exhausts memory/disk - a slow-motion outage that's easy to miss "
            "until it's critical.",
     "method": "Drive a producer faster than its consumer can process for a sustained period.",
     "hypothesis": "Backpressure (rate limiting the producer, or shedding load) kicks in before the "
                   "queue grows large enough to threaten memory/disk.",
     "blast_radius": "A single non-critical queue/topic in a test environment.",
     "abort_if": "The queue grows unbounded with no backpressure/alerting.",
     "metrics": "Queue depth over time, backpressure trigger point, consumer lag.",
     "reference": "Common message-queue SRE practice"},
    {"id": "CH-56", "name": "Memory Leak Under Sustained Load", "category": "Application",
     "why": "Slow memory leaks often pass every short-lived test and only manifest after hours/days "
            "of sustained production traffic - by which point they cause a hard-to-diagnose OOM "
            "crash.",
     "method": "Run sustained, realistic load against a service for an extended soak period (hours, "
               "not minutes) while tracking memory usage.",
     "hypothesis": "Memory usage plateaus (doesn't grow unbounded) under sustained steady-state "
                   "load.",
     "blast_radius": "A single non-critical instance in a soak-test environment.",
     "abort_if": "Memory grows without bound and threatens an OOM crash before the soak completes.",
     "metrics": "Memory usage over time (trend, not just a snapshot), GC frequency, restart/OOM count.",
     "reference": "Common performance/soak-testing SRE practice"},
    {"id": "CH-57", "name": "Long-Running Transaction Lock Contention", "category": "Application",
     "why": "A single long-running database transaction can hold locks that block many shorter, "
            "unrelated transactions - a common cause of mysterious latency spikes that don't "
            "correlate with overall load.",
     "method": "Run a deliberately long-running transaction against a table that other, "
               "shorter-lived transactions also write to.",
     "hypothesis": "Lock scope/duration is minimized enough that unrelated transactions aren't "
                   "significantly delayed by the long-running one.",
     "blast_radius": "A single non-critical table in a test environment.",
     "abort_if": "Unrelated transactions are blocked long enough to breach their own SLA.",
     "metrics": "Lock wait time for other transactions, long-running transaction duration, deadlock count.",
     "reference": "Common database SRE practice (lock contention analysis)"},
    {"id": "CH-58", "name": "Third-Party SDK/Webhook Delayed Callback", "category": "Application",
     "why": "Systems that depend on an external webhook/callback to complete a workflow (payment "
            "confirmation, OAuth callback, delivery notification) rarely test what happens when "
            "that callback is very late or never arrives.",
     "method": "Delay or drop a third-party webhook/callback that a workflow depends on to "
               "complete.",
     "hypothesis": "The workflow has a timeout/reconciliation job that resolves the pending state "
                   "correctly instead of leaving it stuck indefinitely.",
     "blast_radius": "A single non-critical workflow in a test/sandbox third-party integration.",
     "abort_if": "The workflow is left in a permanently pending/inconsistent state.",
     "metrics": "Time-to-resolution for a missing callback, stuck-workflow count, reconciliation "
               "job success rate.",
     "reference": "Common practice for asynchronous third-party integrations"},
    {"id": "CH-59", "name": "Pagination/Cursor Drift Under Concurrent Writes", "category": "Application",
     "why": "Paginating through a large result set while other requests are concurrently "
            "writing/deleting rows can cause records to be skipped or duplicated across pages - a "
            "subtle correctness bug that only shows up under real concurrent load.",
     "method": "Paginate through a dataset with a client while a separate process concurrently "
               "inserts/deletes rows in it.",
     "hypothesis": "The pagination approach (cursor-based, not offset-based, or otherwise "
                   "consistency-aware) doesn't skip or duplicate records under concurrent writes.",
     "blast_radius": "A single non-critical dataset/endpoint in a test environment.",
     "abort_if": "Records are silently skipped or duplicated across pages.",
     "metrics": "Skipped/duplicated record count across a full pagination pass.",
     "reference": "Common API-design practice (cursor vs. offset pagination under concurrency)"},
    {"id": "CH-60", "name": "Graceful Shutdown Failure", "category": "Application",
     "why": "Every deploy, scale-in, and instance replacement sends a termination signal - if a "
            "service doesn't drain in-flight requests before exiting, this routine event causes "
            "user-visible errors on every single deploy.",
     "method": "Send a termination signal (SIGTERM) to an instance mid-request and observe whether "
               "in-flight requests complete before the process exits.",
     "hypothesis": "The service catches the termination signal, stops accepting new requests, "
                   "finishes in-flight ones within the grace period, then exits cleanly.",
     "blast_radius": "A single instance in a test environment, during a normal request load.",
     "abort_if": "In-flight requests are dropped/errored on every termination, not just this one.",
     "metrics": "In-flight request completion rate, error rate during termination, shutdown duration.",
     "reference": "Common Kubernetes/container SRE practice (graceful shutdown / PreStop hooks)"},

    # -- more Data --
    {"id": "CH-61", "name": "Read Replica Lag Spike", "category": "Data",
     "why": "Applications that read from replicas to reduce primary load often assume near-real-time "
            "replication - a lag spike (from a heavy write burst, network blip, or replica "
            "overload) can silently serve stale data.",
     "method": "Induce a replication lag spike (e.g. a heavy write burst) and observe reads served "
               "from the lagging replica.",
     "hypothesis": "Read-your-own-writes-sensitive operations route to the primary (or wait for "
                   "replica catch-up) rather than silently returning stale data.",
     "blast_radius": "A single non-critical replica in a test environment.",
     "abort_if": "User-visible read-your-own-writes inconsistency occurs with no mitigation.",
     "metrics": "Replication lag, stale-read count, primary fallback rate.",
     "reference": "Common database SRE practice (read replica consistency)"},
    {"id": "CH-62", "name": "Distributed Transaction (Saga) Partial Failure", "category": "Data",
     "why": "Sagas/distributed transactions that span multiple services can fail partway through - "
            "if compensating actions aren't reliable, the system is left in an inconsistent state "
            "across services.",
     "method": "Fail one step of a multi-step saga/distributed transaction after earlier steps have "
               "already committed.",
     "hypothesis": "The compensating transaction(s) run reliably, returning the system to a "
                   "consistent state across all involved services.",
     "blast_radius": "A single non-critical saga/workflow in a test environment.",
     "abort_if": "The system is left in a permanently inconsistent cross-service state.",
     "metrics": "Compensation success rate, time-to-consistency, manual-intervention count.",
     "reference": "Common practice for saga/distributed-transaction patterns"},
    {"id": "CH-63", "name": "Search Index Corruption / Rebuild", "category": "Data",
     "why": "Search/analytics indexes (Elasticsearch, Solr, etc.) can drift from the source of "
            "truth or become corrupted - teams need to know how long a full rebuild takes and what "
            "users see in the meantime.",
     "method": "Corrupt or delete a non-critical search index (in a test environment) and trigger a "
               "full rebuild from the source of truth.",
     "hypothesis": "The application degrades gracefully during the rebuild (e.g. falls back to a "
                   "simpler query path) rather than returning errors to users.",
     "blast_radius": "A single non-critical index in a test environment.",
     "abort_if": "Users see hard errors (rather than degraded results) during the rebuild.",
     "metrics": "Rebuild duration, query error rate during rebuild, fallback-path usage rate.",
     "reference": "Common search-infrastructure SRE practice"},
    {"id": "CH-64", "name": "Data Migration Rollback Under Load", "category": "Data",
     "why": "Migration rollback plans are rarely tested under real production load - a rollback "
            "that works fine against an idle database can fail or corrupt data when live traffic "
            "is still writing to it.",
     "method": "Run a data migration partway, then execute its documented rollback while realistic "
               "read/write load continues against the table.",
     "hypothesis": "The rollback completes cleanly under load, restoring the prior schema/data state "
                   "without data loss or corruption.",
     "blast_radius": "A single non-critical table/migration in a staging environment with load "
                     "replay.",
     "abort_if": "The rollback fails, hangs, or corrupts/loses data under load.",
     "metrics": "Rollback duration under load, data-integrity check results, error rate during "
               "rollback.",
     "reference": "Common database-migration SRE practice"},
    {"id": "CH-65", "name": "Multi-Region Data Replication Conflict", "category": "Data",
     "why": "Multi-region active-active data stores resolve write conflicts by some policy "
            "(last-write-wins, vector clocks, CRDTs) - most teams have never actually watched that "
            "policy resolve a real conflict and checked whether the result is sane.",
     "method": "Write conflicting updates to the same record in two regions within the replication "
               "window and observe the resolved result.",
     "hypothesis": "The conflict resolves according to the documented policy, and the result is an "
                   "application-valid state (not a nonsensical merge).",
     "blast_radius": "A single non-critical record/table in a test environment.",
     "abort_if": "The resolved result is invalid at the application level (e.g. a negative balance).",
     "metrics": "Conflict count, resolution correctness rate, resolution time.",
     "reference": "Common multi-region active-active data store practice (CRDTs, vector clocks, LWW)"},
    {"id": "CH-66", "name": "ETL/Batch Job Partial Failure Mid-Run", "category": "Data",
     "why": "A batch/ETL job that fails halfway through can leave downstream data in a partially "
            "updated state - without idempotent, resumable design, a retry can double-process or "
            "skip records.",
     "method": "Kill a batch/ETL job partway through a run and re-trigger it.",
     "hypothesis": "The job is idempotent/resumable - re-running it produces the same correct final "
                   "state without double-processing or skipping records.",
     "blast_radius": "A single non-critical batch job against a test dataset.",
     "abort_if": "Records are double-processed or skipped on re-run.",
     "metrics": "Record processing correctness after re-run, job resumption time.",
     "reference": "Common data-pipeline SRE practice (idempotent, checkpointed ETL)"},
    {"id": "CH-67", "name": "Object Storage Eventual Consistency Surprise", "category": "Data",
     "why": "Object storage systems that offer only eventual consistency for certain operations "
            "(overwrite PUTs, list-after-write in some backends/regions) can cause a read "
            "immediately after a write to return stale or missing data.",
     "method": "Write/overwrite an object and immediately read it back (or list the bucket) from a "
               "different region/replica than the write went to.",
     "hypothesis": "The application either uses a storage tier with strong read-after-write "
                   "consistency, or explicitly tolerates/handles the eventual-consistency window.",
     "blast_radius": "A single non-critical object/bucket in a test environment.",
     "abort_if": "The application assumes strong consistency and breaks visibly when it isn't there.",
     "metrics": "Read-after-write staleness window, stale-read/list count.",
     "reference": "Common object-storage practice (S3-style consistency models)"},

    # -- more Deployment --
    {"id": "CH-68", "name": "Canary Analysis False Positive/Negative", "category": "Deployment",
     "why": "Automated canary analysis is only as good as its metrics/thresholds - a canary that "
            "passes a genuinely bad release (false negative) or blocks a genuinely good one (false "
            "positive) undermines the whole safety net.",
     "method": "Deploy a canary with a deliberately introduced regression (e.g. slightly elevated "
               "error rate) and separately a deliberately clean release, and check whether the "
               "canary analysis calls each one correctly.",
     "hypothesis": "The canary analysis correctly flags the regression and correctly passes the "
                   "clean release, within its documented sensitivity.",
     "blast_radius": "A single non-critical service's canary stage.",
     "abort_if": "The canary analysis produces the wrong call in either direction repeatedly.",
     "metrics": "False-positive rate, false-negative rate, canary decision time.",
     "reference": "Common progressive-delivery SRE practice (canary analysis)"},
    {"id": "CH-69", "name": "Blue-Green Cutover DNS Propagation Delay", "category": "Deployment",
     "why": "Blue-green deploys that rely on a DNS cutover assume propagation is instant - in "
            "reality, cached resolvers/clients can keep hitting the old (\"blue\") environment for "
            "minutes after the cutover.",
     "method": "Perform a blue-green DNS cutover and monitor traffic to the old environment "
               "afterward.",
     "hypothesis": "The old environment is kept running (not torn down) for a defined grace period "
                   "long enough to absorb DNS-caching stragglers.",
     "blast_radius": "A single non-critical service's blue-green cutover in staging.",
     "abort_if": "The old environment is torn down before straggler traffic has fully drained.",
     "metrics": "Traffic-to-old-environment decay curve, error rate for stragglers.",
     "reference": "Common blue-green deployment SRE practice"},
    {"id": "CH-70", "name": "Database Migration Incompatible With Old App Version", "category": "Deployment",
     "why": "During a rolling deploy, old and new application versions run simultaneously against "
            "the same database - a migration that isn't backward-compatible with the old version "
            "breaks it for the entire rollout window.",
     "method": "Apply a database migration and then run the previous application version against "
               "the migrated schema, as would happen mid-rollout.",
     "hypothesis": "The old application version continues to function correctly against the new "
                   "schema (the migration was designed to be backward-compatible).",
     "blast_radius": "A single non-critical service's schema/rollout in staging.",
     "abort_if": "The old version errors out against the new schema during the simulated rollout "
                "window.",
     "metrics": "Old-version error rate against new schema, rollout window duration.",
     "reference": "Common practice (expand/contract, backward-compatible migrations)"},
    {"id": "CH-71", "name": "Autoscaler Misfire", "category": "Deployment",
     "why": "A misconfigured autoscaler can scale to zero under a brief lull (causing a cold-start "
            "outage) or scale up runaway on a metric spike that doesn't reflect real demand (causing "
            "a cost/capacity incident) - both are common and rarely rehearsed.",
     "method": "Trigger a brief, artificial metric spike/lull that shouldn't warrant a real scaling "
               "response, and observe the autoscaler's behavior.",
     "hypothesis": "Scaling policies (cooldowns, min-instance floors, smoothing windows) prevent "
                   "an over-reaction to a brief, non-representative metric change.",
     "blast_radius": "A single non-critical service's autoscaling group in a test environment.",
     "abort_if": "The service scales to zero (causing a cold-start outage) or scales up so far it "
                "causes a cost/capacity incident.",
     "metrics": "Instance count over time, cold-start latency if it occurs, scaling event count.",
     "reference": "Common autoscaling SRE practice"},
    {"id": "CH-72", "name": "CI/CD Pipeline Credential Expiry Mid-Release", "category": "Deployment",
     "why": "A deploy pipeline's own credentials (registry push tokens, cloud deploy roles) can "
            "expire mid-release, leaving a rollout half-finished with no clear signal about why it "
            "stalled.",
     "method": "Expire/revoke a CI/CD pipeline's credentials partway through a multi-stage release.",
     "hypothesis": "The pipeline fails the current stage with a clear, actionable error and does not "
                   "leave the release in an ambiguous or partially-applied state.",
     "blast_radius": "A single non-critical service's pipeline in a test/staging environment.",
     "abort_if": "The release is left in an ambiguous state with no clear indication of what "
                "deployed successfully.",
     "metrics": "Time-to-clear-error, state clarity after failure (can you tell what's deployed "
               "where), recovery time.",
     "reference": "Common CI/CD SRE practice"},
    {"id": "CH-73", "name": "Multi-Service Version Skew", "category": "Deployment",
     "why": "A breaking API contract change rolled out to one service before its callers/callees are "
            "updated causes errors that only exist during the rollout window - and are hard to "
            "reproduce afterward since neither the old nor new steady state is broken.",
     "method": "Roll out a breaking (non-backward-compatible) API change to one service while its "
               "callers remain on the old contract, and hold that mixed state.",
     "hypothesis": "The change is actually backward-compatible despite being labeled \"breaking\" in "
                   "review, or the rollout is gated so mixed-version calls never actually occur.",
     "blast_radius": "A single non-critical service pair in staging.",
     "abort_if": "Calls fail during the mixed-version window in a way that would affect real users.",
     "metrics": "Error rate during mixed-version window, contract-validation failure count.",
     "reference": "Common practice (API versioning / contract testing across a rollout)"},
    {"id": "CH-74", "name": "Infrastructure-as-Code Drift", "category": "Deployment",
     "why": "A manual emergency change made directly to production infrastructure (bypassing IaC) "
            "can be silently reverted the next time someone applies the Terraform/CloudFormation "
            "template - reintroducing a bug that was already fixed once.",
     "method": "Make a manual out-of-band change to a resource also managed by IaC, then run the "
               "next scheduled/triggered IaC apply.",
     "hypothesis": "Drift is detected and flagged before the apply silently reverts the manual "
                   "change, giving someone a chance to reconcile it deliberately.",
     "blast_radius": "A single non-critical resource in a test environment's IaC-managed stack.",
     "abort_if": "The manual change is silently reverted with no drift detection/alert at all.",
     "metrics": "Drift-detection rate, time between drift occurring and being flagged.",
     "reference": "Common IaC SRE practice (drift detection)"},

    # -- Security --
    {"id": "CH-75", "name": "Expired/Revoked TLS Client Certificate", "category": "Security",
     "why": "Mutual-TLS (mTLS) setups between services depend on certificates that expire or get "
            "revoked - if rotation isn't automated and monitored, an expiry silently breaks "
            "service-to-service auth at the worst possible moment.",
     "method": "Let (or force) a client certificate expire, or explicitly revoke it, and observe "
               "the resulting service-to-service call.",
     "hypothesis": "The failure is caught and alerted on well before expiry (via a monitored "
                   "certificate-expiry dashboard), not discovered only when calls start failing.",
     "blast_radius": "A single non-critical service-to-service mTLS pair in a test environment.",
     "abort_if": "The expiry causes an outage with no prior warning/alert.",
     "metrics": "Time-to-alert before expiry, call failure rate after expiry, rotation success rate.",
     "reference": "Common mTLS/PKI SRE practice"},
    {"id": "CH-76", "name": "Auth Token/Session Store Outage", "category": "Security",
     "why": "Centralized session/token stores (often Redis-backed) are a single point of failure "
            "for authentication across an entire platform - if it goes down, even already-logged-in "
            "users can be locked out.",
     "method": "Make the session/token store unavailable while authenticated users are actively "
               "using the system.",
     "hypothesis": "Already-authenticated requests keep working for a bounded grace period (e.g. via "
                   "a short-lived local cache or stateless tokens), rather than immediately logging "
                   "everyone out.",
     "blast_radius": "A single non-critical session store instance/shard in a test environment.",
     "abort_if": "All active users are immediately logged out platform-wide.",
     "metrics": "Session validation failure rate, time-to-recovery, re-authentication rate.",
     "reference": "Common auth-infrastructure SRE practice"},
    {"id": "CH-77", "name": "Rate-Limiter Bypass Under Distributed Pattern", "category": "Security",
     "why": "Per-IP or per-key rate limiters can be trivially bypassed by a distributed request "
            "pattern (many source IPs, rotating keys) - if that's the only protection, the backend "
            "has no real defense against an actual distributed abuse pattern.",
     "method": "Simulate a distributed request pattern (many source identities, each individually "
               "under the rate limit) against a rate-limited endpoint.",
     "hypothesis": "A secondary, aggregate-level protection (global rate limits, anomaly detection, "
                   "WAF rules) catches the pattern even though no single identity is over its limit.",
     "blast_radius": "A single non-critical endpoint in a test environment, using synthetic "
                     "identities only.",
     "abort_if": "The backend is measurably impacted with no secondary protection triggering at all.",
     "metrics": "Backend resource impact, secondary-protection trigger rate, aggregate request rate.",
     "reference": "Common API-security/rate-limiting practice"},
    {"id": "CH-78", "name": "Secrets Manager Unavailable at Boot", "category": "Security",
     "why": "A service that fetches secrets from a central secrets manager at startup can fail to "
            "boot at all if that dependency is down - turning a routine restart/scale-out event "
            "into an outage.",
     "method": "Make the secrets manager unavailable, then trigger a restart or scale-out of a "
               "dependent service.",
     "hypothesis": "The service uses a cached/last-known-good secret (with a bounded staleness "
                   "window) to start successfully, rather than failing to boot entirely.",
     "blast_radius": "A single non-critical service's restart/scale-out in a test environment.",
     "abort_if": "The service cannot start at all during a routine restart/scale-out.",
     "metrics": "Boot success rate during the outage, secret cache staleness, time-to-recovery.",
     "reference": "Common secrets-management SRE practice"},
    {"id": "CH-79", "name": "IAM Role/Permission Drift", "category": "Security",
     "why": "An overly-restrictive IAM policy change (often made to tighten security) can silently "
            "break a legitimate workflow that depended on a permission nobody remembered was "
            "needed.",
     "method": "Apply a tightened IAM policy to a non-critical role/service and exercise its full "
               "set of legitimate workflows.",
     "hypothesis": "All legitimate workflows continue to function; any that break are caught by "
                   "this test before the tightened policy reaches production broadly.",
     "blast_radius": "A single non-critical role, tested against staging workflows only.",
     "abort_if": "A legitimate workflow breaks and would have gone undetected without this test.",
     "metrics": "Workflow success rate under the tightened policy, permission-denied error count.",
     "reference": "Common IAM/least-privilege SRE practice"},
    {"id": "CH-80", "name": "Dependency Vulnerability Patch Rollback Under Pressure", "category": "Security",
     "why": "An emergency security patch applied under time pressure can introduce its own "
            "regression - teams need a rehearsed, fast rollback path for exactly this scenario, not "
            "one invented during a real incident.",
     "method": "Apply a security patch to a non-critical dependency in staging, verify it causes a "
               "regression, then execute the documented rollback under a simulated time-pressure "
               "drill.",
     "hypothesis": "The rollback completes within an acceptable time and restores prior behavior "
                   "cleanly, without needing to improvise.",
     "blast_radius": "A single non-critical dependency/service in staging.",
     "abort_if": "The rollback path doesn't exist, is undocumented, or takes an unacceptably long "
                "time.",
     "metrics": "Rollback time, regression-detection time, whether the runbook was followed as "
               "written.",
     "reference": "Common security-patching/incident-response SRE practice"},
    {"id": "CH-81", "name": "WAF Rule Misfire", "category": "Security",
     "why": "A new or tuned WAF rule can start blocking legitimate traffic (a false positive) - "
            "since it's a security control, teams sometimes hesitate to loosen it quickly even when "
            "it's actively causing an outage for real users.",
     "method": "Deploy a stricter WAF rule in a test/staging environment and run a realistic mix of "
               "legitimate traffic patterns through it.",
     "hypothesis": "Legitimate traffic passes through unaffected; if the rule does cause "
                   "false positives, they're caught here rather than in production.",
     "blast_radius": "A single non-critical endpoint/rule in staging, synthetic traffic only.",
     "abort_if": "Legitimate traffic patterns are blocked and this would have gone undetected "
                "without the test.",
     "metrics": "False-positive block rate, legitimate-traffic pass rate.",
     "reference": "Common WAF/edge-security SRE practice"},
    {"id": "CH-82", "name": "Credential Stuffing / Brute-Force Traffic Spike", "category": "Security",
     "why": "A credential-stuffing attack looks like a traffic spike of login attempts - systems "
            "need to know whether their login path degrades gracefully (and defends itself) under "
            "that specific shape of load, not just generic traffic.",
     "method": "Simulate a high-volume burst of login attempts against a test/staging login "
               "endpoint using synthetic, non-real credentials.",
     "hypothesis": "Account-lockout/rate-limiting/CAPTCHA defenses engage without degrading the "
                   "login experience for legitimate concurrent users.",
     "blast_radius": "A single non-critical login endpoint in staging, synthetic traffic only.",
     "abort_if": "Legitimate concurrent logins are measurably degraded, or no defense engages at "
                "all.",
     "metrics": "Defense trigger rate/time, legitimate-login latency during the burst, backend "
               "resource impact.",
     "reference": "Common auth-security SRE practice"},
    {"id": "CH-83", "name": "Audit Log Pipeline Failure", "category": "Security",
     "why": "If the pipeline that ships security/audit events to long-term storage or a SIEM fails "
            "silently, an organization can lose visibility into exactly the events it needs most - "
            "and not know it until an incident investigation comes up empty.",
     "method": "Interrupt the audit-log shipping pipeline (e.g. block the SIEM endpoint) while "
               "security-relevant events continue to occur.",
     "hypothesis": "The failure is detected and alerted on quickly, and events are buffered/retried "
                   "rather than silently dropped.",
     "blast_radius": "A single non-critical audit-log stream in a test environment.",
     "abort_if": "Events are silently dropped with no alert and no retry/buffer.",
     "metrics": "Time-to-alert, event-loss count, buffer/retry success rate once the pipeline "
               "recovers.",
     "reference": "Common security-observability SRE practice"},

    # -- Concurrency / Scaling --
    {"id": "CH-84", "name": "Thundering Herd on Service Restart", "category": "Concurrency",
     "why": "When a service (or its clients) restarts, every client can reconnect/retry at almost "
            "the exact same instant, producing a load spike far larger than steady-state traffic - "
            "right when the service is least ready for it.",
     "method": "Restart a service (or simulate many clients reconnecting simultaneously) and "
               "measure the resulting load spike.",
     "hypothesis": "Jittered/staggered reconnect logic on the client side spreads the reconnection "
                   "load out, avoiding a sharp spike.",
     "blast_radius": "A single non-critical service in a test environment.",
     "abort_if": "The reconnect spike is large enough to cause a secondary outage.",
     "metrics": "Peak request rate at reconnect, jitter effectiveness, secondary error rate.",
     "reference": "Common practice (jittered backoff / thundering herd avoidance)"},
    {"id": "CH-85", "name": "Distributed Lock Contention Under High Concurrency", "category": "Concurrency",
     "why": "A distributed lock that works fine at low concurrency can become a severe bottleneck "
            "(or a source of timeouts/errors) once concurrency rises to production-representative "
            "levels.",
     "method": "Drive high-concurrency contention against a distributed lock/resource that was only "
               "previously tested at low concurrency.",
     "hypothesis": "Lock wait times/timeout rates stay within an acceptable bound as concurrency "
                   "rises, or the design uses finer-grained locking to avoid the bottleneck "
                   "entirely.",
     "blast_radius": "A single non-critical lock/resource in a load-test environment.",
     "abort_if": "Lock wait times grow unboundedly or timeout rates spike sharply with concurrency.",
     "metrics": "Lock wait time vs. concurrency level, timeout rate, effective throughput.",
     "reference": "Common concurrency/distributed-systems SRE practice"},
    {"id": "CH-86", "name": "Autoscaling Cold-Start Latency", "category": "Concurrency",
     "why": "New instances added by an autoscaler often aren't instantly ready (JIT warmup, "
            "connection pool priming, cache population) - if traffic hits them immediately, users "
            "can see a wave of slow/failed requests right after a scale-up.",
     "method": "Trigger a scale-up event under load and measure request latency/error rate on newly "
               "added instances specifically.",
     "hypothesis": "New instances are warmed up (or held out of rotation) until they can serve "
                   "requests at normal latency, rather than receiving full traffic immediately.",
     "blast_radius": "A single non-critical service's scale-up event in a load-test environment.",
     "abort_if": "New instances serve a meaningfully higher error/latency rate than steady-state "
                "ones.",
     "metrics": "New-instance latency/error rate vs. steady-state, time-to-warm.",
     "reference": "Common autoscaling SRE practice (warmup / readiness gating)"},
    {"id": "CH-87", "name": "Connection Pool Exhaustion Under Burst Traffic", "category": "Concurrency",
     "why": "A connection pool sized for average load can exhaust completely during a burst, "
            "causing every request beyond the pool size to queue or fail - a very common, very "
            "avoidable outage.",
     "method": "Drive a short, sharp burst of concurrent requests well beyond the configured "
               "connection pool size.",
     "hypothesis": "Requests beyond the pool size queue briefly and are served (or are rejected "
                   "quickly with a clear error) rather than hanging indefinitely.",
     "blast_radius": "A single non-critical connection pool/service in a load-test environment.",
     "abort_if": "Requests hang indefinitely instead of queuing briefly or failing fast.",
     "metrics": "Queue wait time, pool utilization, request failure/timeout rate during the burst.",
     "reference": "Common connection-pooling SRE practice"},
    {"id": "CH-88", "name": "Race Condition in Idempotency Handling", "category": "Concurrency",
     "why": "Idempotency-key logic itself can have a race condition - if two identical requests "
            "arrive close enough together, a naive check-then-act implementation can let both "
            "through before either one records the key.",
     "method": "Send two identical idempotency-keyed requests simultaneously (not sequentially) "
               "against a write endpoint.",
     "hypothesis": "The idempotency check is atomic (a proper compare-and-set, not a check-then-act "
                   "race), so exactly one of the two requests performs the action.",
     "blast_radius": "A single non-critical write endpoint in a test environment.",
     "abort_if": "Both simultaneous requests perform the action (a real duplicate).",
     "metrics": "Duplicate-action rate under simultaneous requests, idempotency-check atomicity.",
     "reference": "Common practice (atomic idempotency-key implementation)"},
    {"id": "CH-89", "name": "Hot Partition / Hot Key", "category": "Concurrency",
     "why": "Sharded/partitioned systems assume roughly even key distribution - a single "
            "disproportionately popular key or partition can become a bottleneck that no amount of "
            "horizontal scaling elsewhere fixes.",
     "method": "Drive disproportionate traffic at a single shard key/partition while overall system "
               "load stays moderate.",
     "hypothesis": "The hot key/partition is detected and mitigated (e.g. via key splitting, "
                   "caching, or a dedicated fast path) before it becomes a system-wide bottleneck.",
     "blast_radius": "A single non-critical key/partition in a load-test environment.",
     "abort_if": "The hot key measurably degrades performance for unrelated keys/partitions.",
     "metrics": "Hot-partition latency/throughput, cross-partition impact, detection time.",
     "reference": "Common sharding/partitioning SRE practice"},
    {"id": "CH-90", "name": "Horizontal Scale-In Data Loss", "category": "Concurrency",
     "why": "When an autoscaler removes an instance, any in-flight request or in-memory state on "
            "that instance can be lost if it's terminated without draining first - an easy-to-miss "
            "gap since scale-in usually happens during low load, when it's less noticeable.",
     "method": "Trigger a scale-in event while an instance has in-flight requests or unflushed "
               "in-memory state.",
     "hypothesis": "The instance drains in-flight work (via a PreStop hook/deregistration delay) "
                   "before actual termination, so no in-flight request is lost.",
     "blast_radius": "A single non-critical instance's scale-in event in a test environment.",
     "abort_if": "In-flight requests are dropped or in-memory state is lost on scale-in.",
     "metrics": "In-flight request loss count, drain duration, deregistration-to-termination delay.",
     "reference": "Common autoscaling SRE practice (connection draining on scale-in)"},
    {"id": "CH-91", "name": "Bulkhead Isolation Failure", "category": "Concurrency",
     "why": "Bulkheading is supposed to stop one tenant/workload from starving others of shared "
            "resources (thread pools, connection pools) - if the isolation isn't actually enforced, "
            "one noisy tenant can take the whole shared service down for everyone.",
     "method": "Drive one tenant's traffic to an extreme (well beyond its fair share) against a "
               "multi-tenant service with bulkhead isolation configured.",
     "hypothesis": "Other tenants' performance stays within their SLA despite the one tenant's "
                   "extreme load - the bulkhead actually isolates them.",
     "blast_radius": "A single non-critical multi-tenant service in a load-test environment, "
                     "synthetic tenants only.",
     "abort_if": "Other tenants' performance is measurably degraded by the one tenant's load.",
     "metrics": "Cross-tenant performance impact, resource-pool utilization per tenant.",
     "reference": "Common practice (bulkhead pattern, per resilience4j/Hystrix)"},
    {"id": "CH-92", "name": "Backpressure Propagation Failure Across Service Chain", "category": "Concurrency",
     "why": "In a multi-hop service chain, backpressure needs to propagate all the way back to the "
            "original caller - if any hop in the middle silently absorbs/buffers instead of "
            "signaling back, the whole point of backpressure is defeated.",
     "method": "Slow down the last service in a multi-hop chain and verify that upstream services "
               "correctly signal backpressure all the way back to the original caller.",
     "hypothesis": "Backpressure/slowdown is visible and acted upon at every hop, not silently "
                   "buffered by an intermediate service that then falls over itself.",
     "blast_radius": "A single non-critical service chain in a test environment.",
     "abort_if": "An intermediate service buffers unbounded work instead of propagating "
                "backpressure.",
     "metrics": "Buffer/queue depth at each hop, end-to-end backpressure propagation time.",
     "reference": "Common reactive-systems SRE practice (backpressure propagation)"},

    # -- Observability --
    {"id": "CH-93", "name": "Monitoring/Alerting Pipeline Outage", "category": "Observability",
     "why": "The one system that must never go down quietly is the one that tells you everything "
            "else is down - a monitoring/alerting outage during a real incident means responders "
            "are flying blind exactly when they need visibility most.",
     "method": "Simulate an outage of the monitoring/alerting pipeline itself (e.g. block the "
               "metrics backend or alert-routing service) during a drill.",
     "hypothesis": "A secondary/independent alerting path (or a dead-man's-switch alert) notifies "
                   "the team that monitoring itself is down, rather than the team simply not "
                   "noticing anything is wrong.",
     "blast_radius": "A single non-critical monitoring pipeline/environment.",
     "abort_if": "There is no secondary signal at all that monitoring has failed.",
     "metrics": "Time-to-detect the monitoring outage itself, secondary-alert trigger success.",
     "reference": "Common SRE practice (monitoring the monitors / dead-man's switch)"},
    {"id": "CH-94", "name": "Log Aggregation Backpressure", "category": "Observability",
     "why": "A sudden spike in log volume (often caused by the very incident you're trying to "
            "debug) can overwhelm the log aggregation pipeline, dropping exactly the logs needed "
            "to diagnose what's happening.",
     "method": "Drive a sudden, large spike in log volume from a service and observe whether logs "
               "are dropped or delayed in the aggregation pipeline.",
     "hypothesis": "The pipeline applies backpressure/sampling gracefully (prioritizing error-level "
                   "logs) rather than silently dropping logs indiscriminately.",
     "blast_radius": "A single non-critical service's log stream in a test environment.",
     "abort_if": "Error-level logs are dropped at the same rate as debug-level ones during the "
                "spike.",
     "metrics": "Log-drop rate by severity, pipeline lag during the spike, sampling effectiveness.",
     "reference": "Common log-pipeline SRE practice"},
    {"id": "CH-95", "name": "Metrics Cardinality Explosion", "category": "Observability",
     "why": "A single bad label choice (e.g. including a user ID or full URL path as a metric "
            "label) can cause a cardinality explosion that overwhelms the monitoring system itself, "
            "taking down dashboards and alerts platform-wide.",
     "method": "Introduce a high-cardinality label on a metric in a test monitoring environment and "
               "observe the monitoring system's behavior under the resulting series count.",
     "hypothesis": "Cardinality limits/guards catch the problem (rejecting or sampling the "
                   "offending metric) before the monitoring system itself degrades for everyone "
                   "else.",
     "blast_radius": "A single non-critical metric/namespace in a test monitoring environment.",
     "abort_if": "The monitoring system degrades or becomes unavailable for unrelated "
                "services/metrics.",
     "metrics": "Series count growth, monitoring system query latency, guard/limit trigger rate.",
     "reference": "Common metrics/observability SRE practice (cardinality limits)"},
    {"id": "CH-96", "name": "Distributed Tracing Sampling Gap", "category": "Observability",
     "why": "Aggressive trace sampling (needed to control cost/volume) can mean the exact request "
            "that failed during an incident was never sampled - leaving responders without the "
            "one trace they actually need.",
     "method": "Induce a failure in a request path under the normal sampling rate and check whether "
               "a trace for that specific failed request exists.",
     "hypothesis": "Error-biased sampling (always sample errors/high-latency requests, regardless "
                   "of the base sampling rate) ensures a trace exists for failures specifically.",
     "blast_radius": "A single non-critical request path in a test tracing environment.",
     "abort_if": "Failed requests are sampled at the same low rate as successful ones, with no "
                "error-biasing.",
     "metrics": "Trace-availability rate for failed requests specifically, overall sampling rate.",
     "reference": "Common distributed-tracing SRE practice (error-biased/tail-based sampling)"},
    {"id": "CH-97", "name": "On-Call Alert Fatigue / Missed Page", "category": "Observability",
     "why": "An alert-routing misconfiguration, an over-noisy alert policy, or a paging-provider "
            "outage can all result in the same failure: a real incident's page never reaches a "
            "human, or reaches one who's learned to ignore pages from that source.",
     "method": "Trigger a genuine-looking alert through the full paging path (not a synthetic test "
               "alert) during a scheduled drill, without pre-warning the on-call responder of the "
               "exact timing.",
     "hypothesis": "The page reaches the responder within the target acknowledgment time, through "
                   "the expected channel, and is acted on rather than dismissed as noise.",
     "blast_radius": "A single scheduled on-call drill, with the team's awareness that drills occur "
                     "periodically (just not exactly when).",
     "abort_if": "The page is missed/ignored entirely with no escalation to a secondary responder.",
     "metrics": "Time-to-acknowledge, escalation-to-secondary success rate, false-alarm/noise ratio "
               "over the preceding period.",
     "reference": "Common incident-response SRE practice (on-call health / alert fatigue)"},

    # -- People / Process (Game Day) --
    {"id": "CH-98", "name": "Runbook Accuracy Drill", "category": "People/Process",
     "why": "Runbooks rot - steps reference decommissioned tools, stale dashboards, or people who've "
            "left the team. The only way to know a runbook actually works is to have someone follow "
            "it verbatim, not from memory.",
     "method": "Have a responder (ideally someone unfamiliar with the specific system) follow a "
               "documented runbook step-by-step during a simulated incident, without deviating from "
               "what's written.",
     "hypothesis": "The runbook is accurate and complete enough that a reasonably skilled but "
                   "unfamiliar responder can resolve the simulated incident using only what's "
                   "written.",
     "blast_radius": "A single scheduled drill, on a non-production system.",
     "abort_if": "The runbook is so out of date that following it verbatim would make a real "
                "incident worse.",
     "metrics": "Runbook completion success, number of stale/incorrect steps found, time-to-resolve "
               "following the runbook.",
     "reference": "Common SRE game-day practice (runbook validation)"},
    {"id": "CH-99", "name": "Communication Channel Outage During Incident", "category": "People/Process",
     "why": "Teams that coordinate incidents entirely through one tool (Slack, PagerDuty, a single "
            "video-call link) have a hidden single point of failure in their own incident-response "
            "process, not just their infrastructure.",
     "method": "During a scheduled drill, simulate the primary communication channel being "
               "unavailable partway through the response and observe how the team adapts.",
     "hypothesis": "The team has (and successfully switches to) a documented backup communication "
                   "channel without significant coordination breakdown.",
     "blast_radius": "A single scheduled drill.",
     "abort_if": "The team has no backup channel and coordination effectively stops.",
     "metrics": "Time-to-switch to backup channel, coordination gap duration, whether it's "
               "documented anywhere beforehand.",
     "reference": "Common incident-response game-day practice"},
    {"id": "CH-100", "name": "Key-Person Dependency Drill", "category": "People/Process",
     "why": "Many systems have one person who \"just knows\" how they work - if that person is "
            "unavailable during a real incident (vacation, illness, has left the company), response "
            "time can multiply. The only way to find this out safely is to test it deliberately.",
     "method": "During a scheduled drill, declare the usual primary responder for a system "
               "unavailable and have someone else lead the response instead.",
     "hypothesis": "A secondary responder, using existing documentation and team knowledge, "
                   "resolves the simulated incident within an acceptable time - without needing the "
                   "primary responder.",
     "blast_radius": "A single scheduled drill, on a non-production system.",
     "abort_if": "No one else on the team can make meaningful progress without the primary "
                "responder.",
     "metrics": "Time-to-resolve without the primary responder, documentation gaps identified.",
     "reference": "Common SRE practice (bus-factor / key-person risk drills)"},
    {"id": "CH-101", "name": "Post-Incident Rollback Decision Drill", "category": "People/Process",
     "why": "Deciding whether to roll back or fix-forward under time pressure, with incomplete "
            "information, is a judgment call teams rarely rehearse - the first time it's practiced "
            "for real shouldn't be during an actual customer-impacting incident.",
     "method": "During a scheduled drill, present the team with an ambiguous, partially-diagnosed "
               "simulated incident and a time-boxed window to decide: roll back, or fix forward.",
     "hypothesis": "The team reaches and documents a decision within the time-box, following (or "
                   "consciously deviating from, with reasoning) whatever decision criteria already "
                   "exist.",
     "blast_radius": "A single scheduled drill, tabletop or on a non-production system.",
     "abort_if": "The team cannot reach a decision within the time-box at all, or there's no "
                "documented criteria to even discuss.",
     "metrics": "Time-to-decision, whether the decision was documented, quality of reasoning "
               "captured for the post-mortem.",
     "reference": "Common SRE/incident-response game-day practice (rollback vs. fix-forward drills)"},
]

CATEGORIES = ["Network", "Resource", "State", "Application", "Data", "Deployment",
              "Security", "Concurrency", "Observability", "People/Process"]

CHAOS_PLAN_SYSTEM_PROMPT = """You are a senior chaos engineering / SRE practitioner. You'll be given \
a description of a system/architecture and a list of chaos engineering experiment templates \
(name, category, generic method, generic hypothesis). For EACH experiment given, write a tailored \
version specific to the described system: a concrete hypothesis naming the actual \
services/components involved, a specific method describing exactly what to inject and where, a \
sensible blast radius for a first run, and 2-3 concrete metrics to watch. Ground everything in \
what's actually described - if the system description doesn't give you enough to tailor a \
specific experiment, say so plainly rather than inventing service names.

Return ONLY a valid JSON array (no markdown fences, no prose before/after) of objects, one per \
experiment given, each with exactly these keys: "id" (matching the input id), "tailored_hypothesis", \
"tailored_method", "blast_radius", "metrics" (a short string)."""


def render_experiment_card(exp, tailored=None):
    header = f"{exp['id']} · {exp['name']}  ({exp['category']})"
    with st.expander(header):
        if tailored:
            st.markdown(f"**Hypothesis:** {tailored.get('tailored_hypothesis', exp['hypothesis'])}")
            st.markdown(f"**Method:** {tailored.get('tailored_method', exp['method'])}")
            st.markdown(f"**Blast radius:** {tailored.get('blast_radius', exp['blast_radius'])}")
            st.markdown(f"**Metrics to watch:** {tailored.get('metrics', exp['metrics'])}")
        else:
            st.markdown(f"**Why it matters:** {exp['why']}")
            st.markdown(f"**Hypothesis:** {exp['hypothesis']}")
            st.markdown(f"**Method:** {exp['method']}")
            st.markdown(f"**Blast radius (first run):** {exp['blast_radius']}")
            st.markdown(f"**Abort conditions:** {exp['abort_if']}")
            st.markdown(f"**Metrics to watch:** {exp['metrics']}")
        st.caption(f"Reference: {exp['reference']}")


def _render_library_tab():
    st.caption(f"{len(CHAOS_EXPERIMENTS)} industry-standard chaos engineering experiments, drawn "
               "from the Principles of Chaos Engineering, Netflix's Chaos Monkey/Simian Army, "
               "Gremlin's attack catalogue, Chaos Mesh, AWS Fault Injection Simulator, and common "
               "SRE game-day practice across data, deployment, security, concurrency, "
               "observability, and people/process failures. These are reference templates for "
               "your own game days - to actually run one, use **Live Resilience Probe** (for the "
               "handful safe to check generically over HTTP) or **Get a Runnable Script** (to get "
               "a script/manifest for your own Kubernetes/Docker/AWS/host environment).")
    cat_filter = st.multiselect("Filter by category", CATEGORIES, default=CATEGORIES)
    for exp in CHAOS_EXPERIMENTS:
        if exp["category"] in cat_filter:
            render_experiment_card(exp)


def _render_plan_tab():
    st.caption("Describe your system (or paste in what you already uploaded under Generate "
               "Testcase) and Scout will tailor the selected experiments to it - concrete "
               "hypotheses naming your actual components instead of generic templates.")
    system_desc = st.text_area(
        "Describe the system/architecture to test (components, dependencies, data flow)",
        height=140,
        placeholder="e.g. A Django API behind an ALB, calling a Postgres primary/replica, a Redis "
                    "cache, and a third-party payments API...",
    )
    selected_ids = st.multiselect(
        "Experiments to include in the plan",
        [f"{e['id']} - {e['name']}" for e in CHAOS_EXPERIMENTS],
        default=[f"{e['id']} - {e['name']}" for e in CHAOS_EXPERIMENTS[:8]],
    )
    provider = st.session_state.get("byok_provider", "Anthropic (Claude)")
    api_key = st.session_state.get("byok_api_key", "")
    model = st.session_state.get("byok_model", "")

    generate_disabled = not (system_desc.strip() and selected_ids and api_key)
    if st.button("\U0001F9EA Generate tailored chaos test plan", type="primary", disabled=generate_disabled):
        chosen = [e for e in CHAOS_EXPERIMENTS if f"{e['id']} - {e['name']}" in selected_ids]
        prompt = ("System description:\n" + system_desc.strip() + "\n\nExperiment templates:\n" +
                  "\n".join(f"- {e['id']} ({e['name']}, {e['category']}): {e['method']}" for e in chosen))
        with st.spinner("Tailoring experiments to your system..."):
            try:
                raw = call_model_text(provider, api_key, model, CHAOS_PLAN_SYSTEM_PROMPT,
                                       [{"type": "text", "text": prompt}])
                tailored_list = extract_json_object(raw)
                if isinstance(tailored_list, dict):
                    tailored_list = tailored_list.get("experiments") or list(tailored_list.values())
                tailored_by_id = {t["id"]: t for t in tailored_list if isinstance(t, dict) and "id" in t}
                st.session_state["chaos_plan"] = (chosen, tailored_by_id)
                auth.log_usage(st.session_state["auth_email"], "chaos_plan_generated", "")
            except Exception as e:
                st.error(f"Could not generate a tailored plan: {e}")
    elif generate_disabled:
        st.caption("Describe your system, pick at least one experiment, and add an API key under "
                   "Settings to enable this.")

    plan = st.session_state.get("chaos_plan")
    if plan:
        chosen, tailored_by_id = plan
        st.divider()
        st.markdown("**Tailored chaos test plan**")
        report_lines = ["Scout Chaos Test Plan", ""]
        for exp in chosen:
            t = tailored_by_id.get(exp["id"])
            render_experiment_card(exp, tailored=t)
            report_lines.append(f"{exp['id']} {exp['name']} ({exp['category']})")
            if t:
                report_lines.append(f"  Hypothesis: {t.get('tailored_hypothesis', '')}")
                report_lines.append(f"  Method: {t.get('tailored_method', '')}")
                report_lines.append(f"  Blast radius: {t.get('blast_radius', '')}")
                report_lines.append(f"  Metrics: {t.get('metrics', '')}")
            report_lines.append("")
        st.download_button("\U0001F4E5 Download plan (.txt)", "\n".join(report_lines),
                            file_name="Scout_ChaosTestPlan.txt", mime="text/plain")


def _probe_timeout_tolerance(url):
    try:
        t0 = time.monotonic()
        resp = requests.get(url, timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT})
        elapsed = time.monotonic() - t0
        return {"ok": True, "status": resp.status_code, "elapsed": elapsed}
    except requests.exceptions.Timeout:
        return {"ok": False, "error": f"No response within {REQUEST_TIMEOUT}s."}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _probe_concurrent_burst(url, n=10):
    def _one():
        t0 = time.monotonic()
        try:
            resp = requests.get(url, timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT})
            return {"ok": True, "status": resp.status_code, "elapsed": time.monotonic() - t0}
        except Exception as e:
            return {"ok": False, "error": str(e), "elapsed": time.monotonic() - t0}

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=n) as pool:
        futures = [pool.submit(_one) for _ in range(n)]
        for f in concurrent.futures.as_completed(futures):
            results.append(f.result())
    return results


def _probe_odd_headers(url):
    try:
        headers = {"User-Agent": USER_AGENT, "X-Scout-Chaos-Probe": "a" * 2000,
                   "Accept": "application/this-does-not-exist"}
        resp = requests.get(url, timeout=REQUEST_TIMEOUT, headers=headers)
        return {"ok": True, "status": resp.status_code}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _probe_dns_resolution(url):
    """CH-03 DNS Failure (partial, safe check): how long DNS resolution itself takes, separate
    from the rest of the request - a slow/flaky resolver is invisible in a normal browser check."""
    import socket
    host = urlparse(url).hostname
    if not host:
        return {"ok": False, "error": "Could not parse a hostname from the URL."}
    try:
        t0 = time.monotonic()
        socket.getaddrinfo(host, None)
        elapsed = time.monotonic() - t0
        return {"ok": True, "host": host, "elapsed": elapsed}
    except Exception as e:
        return {"ok": False, "error": str(e), "host": host}


def _probe_https_enforcement(url):
    """CH-32 TLS/SSL related (partial, safe check): if an http:// version of the same host is
    reachable, does it redirect to https rather than silently serving plaintext?"""
    parsed = urlparse(url)
    if parsed.scheme != "https":
        return {"ok": True, "applicable": False}
    http_url = parsed._replace(scheme="http").geturl()
    try:
        resp = requests.get(http_url, timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT},
                             allow_redirects=False)
        redirects_to_https = resp.is_redirect and resp.headers.get("Location", "").startswith("https://")
        return {"ok": True, "applicable": True, "status": resp.status_code,
                "redirects_to_https": redirects_to_https}
    except requests.exceptions.SSLError:
        return {"ok": True, "applicable": True, "redirects_to_https": None,
                "note": "Plain HTTP connection itself failed/was refused - effectively HTTPS-only, which is fine."}
    except Exception as e:
        return {"ok": False, "applicable": True, "error": str(e)}


def _probe_duplicate_request_consistency(url):
    """CH-31 Idempotency Key Collision (partial, safe check, GET-only): fire the same GET request
    twice in quick succession and compare status/response size - a coarse but genuinely safe signal
    for whether repeated identical requests behave consistently (full write-endpoint idempotency
    testing needs a real test endpoint and is out of scope for a generic, safe, consent-only probe)."""
    def _one():
        try:
            resp = requests.get(url, timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT})
            return {"ok": True, "status": resp.status_code, "length": len(resp.content)}
        except Exception as e:
            return {"ok": False, "error": str(e)}
    first, second = _one(), _one()
    return {"first": first, "second": second}


def _run_chaos_probe_job(job, target, burst_size, auth_email):
    """Background-thread worker for the Run resilience probe button (see bg_jobs.py)."""
    job["note"] = "Running safe resilience checks..."
    timeout_result = _probe_timeout_tolerance(target)
    burst_results = _probe_concurrent_burst(target, n=burst_size)
    odd_header_result = _probe_odd_headers(target)
    dns_result = _probe_dns_resolution(target)
    https_result = _probe_https_enforcement(target)
    dup_result = _probe_duplicate_request_consistency(target)
    auth.log_usage(auth_email, "chaos_probe_run", target)
    auth.log_event(auth_email, "chaos_probe_run", target, "")
    job["progress"] = 1.0
    job["note"] = "Done."
    job["result"] = {
        "target": target, "timeout": timeout_result,
        "burst": burst_results, "odd_headers": odd_header_result,
        "dns": dns_result, "https": https_result, "dup": dup_result,
    }


def _render_probe_tab():
    st.caption(f"Safe, consent-gated checks Scout can run directly, right now, against a URL you "
               f"control - ordinary HTTP/DNS requests only (never floods, exhausts resources, kills "
               f"processes, or touches infrastructure). This is the direct \"run it from Scout\" "
               f"path for the handful of the {len(CHAOS_EXPERIMENTS)} experiments above that are "
               f"safe to check generically over the network; for the rest (the ones needing real "
               f"infrastructure access - killing a pod, injecting network partition, stressing a "
               f"host), use the **Get a Runnable Script** tab instead to get something to run "
               f"yourself in an environment you control.")

    # Runs on a background thread (see bg_jobs.py) so the probe survives the user switching to
    # another tab mid-run instead of being silently abandoned.
    _probe_job = bg_jobs.get("chaos_probe_job")
    if _probe_job and _probe_job["status"] == "running":
        st.info("Resilience probe is running in the background - you can safely switch to other "
                "tabs; it'll keep going and the results will be waiting here when you come back.")
        st.progress(_probe_job.get("progress", 0.0), text=_probe_job.get("note", "Working..."))
        bg_jobs.poll_and_rerun()
        return
    elif _probe_job and _probe_job["status"] in ("done", "error"):
        _probe_result, _probe_messages, _probe_err = bg_jobs.finish("chaos_probe_job")
        if _probe_err:
            st.error(f"Resilience probe failed unexpectedly: {_probe_err}")
        elif _probe_result:
            st.session_state["chaos_probe_result"] = _probe_result
        bg_jobs.replay_messages(_probe_messages)

    persist_widget("chaos_probe_url", "")
    url = st.text_input("URL to probe", placeholder="https://your-site.example.com",
                         key="chaos_probe_url")
    save_widget("chaos_probe_url")
    persist_widget("chaos_probe_consent", False)
    consent = st.checkbox("I own this website, or I have written authorization to test it.",
                           key="chaos_probe_consent")
    save_widget("chaos_probe_consent")
    persist_widget("chaos_burst_size", 10)
    burst_size = st.slider("Concurrent requests in the burst test", 2, 30, 10, key="chaos_burst_size")
    save_widget("chaos_burst_size")

    if st.button("\U0001F300 Run resilience probe", type="primary",
                 disabled=not (url.strip() and consent)):
        target = url.strip()
        if not target.lower().startswith(("http://", "https://")):
            target = "https://" + target
        bg_jobs.start("chaos_probe_job", _run_chaos_probe_job, target, burst_size,
                      st.session_state["auth_email"])
        st.rerun()

    result = st.session_state.get("chaos_probe_result")
    if not result:
        return

    st.divider()
    st.markdown(f"**Results for `{result['target']}`**")

    t = result["timeout"]
    if t["ok"]:
        st.success(f"CH-18 Dependency Timeout: responded in {t['elapsed']:.2f}s (HTTP {t['status']}).")
    else:
        st.error(f"CH-18 Dependency Timeout: {t['error']}")

    burst = result["burst"]
    ok_count = sum(1 for r in burst if r["ok"])
    errors = [r for r in burst if not r["ok"]]
    latencies = [r["elapsed"] for r in burst]
    st.markdown(f"**CH-01/CH-11 Concurrent burst ({len(burst)} requests):** "
                f"{ok_count}/{len(burst)} succeeded, {len(errors)} failed.")
    df_burst = pd.DataFrame({"Request #": range(1, len(latencies) + 1), "Latency (s)": latencies})
    st.line_chart(df_burst.set_index("Request #"))
    if errors:
        with st.expander("Burst errors"):
            for e in errors:
                st.write(f"- {e.get('error', 'unknown error')}")

    oh = result["odd_headers"]
    if oh["ok"]:
        status = oh["status"]
        if status < 500:
            st.success(f"CH-20 Odd-header request: handled gracefully (HTTP {status}).")
        else:
            st.warning(f"CH-20 Odd-header request: server returned HTTP {status} - check server-side "
                       "error handling for malformed/oversized headers.")
    else:
        st.error(f"CH-20 Odd-header request: {oh['error']}")

    dns = result.get("dns")
    if dns:
        if dns["ok"]:
            st.success(f"CH-03 DNS resolution: `{dns['host']}` resolved in {dns['elapsed'] * 1000:.0f}ms.")
        else:
            st.error(f"CH-03 DNS resolution: {dns['error']}")

    https = result.get("https")
    if https and https.get("applicable"):
        if https.get("redirects_to_https") is True:
            st.success("CH-32 HTTPS enforcement: plain-HTTP requests are redirected to HTTPS.")
        elif https.get("redirects_to_https") is False:
            st.warning(f"CH-32 HTTPS enforcement: plain HTTP returned {https.get('status')} without "
                       "redirecting to HTTPS - check whether that's intentional.")
        elif https.get("note"):
            st.success(f"CH-32 HTTPS enforcement: {https['note']}")
        elif not https.get("ok"):
            st.info(f"CH-32 HTTPS enforcement check inconclusive: {https.get('error')}")

    dup = result.get("dup")
    if dup:
        f, s = dup["first"], dup["second"]
        if f["ok"] and s["ok"]:
            if f["status"] == s["status"] and abs(f["length"] - s["length"]) < max(50, f["length"] * 0.02):
                st.success("CH-31 Duplicate-request consistency: two identical requests returned "
                           "consistent status/response size.")
            else:
                st.warning(f"CH-31 Duplicate-request consistency: responses differed (status "
                           f"{f['status']} vs {s['status']}, size {f['length']} vs {s['length']} "
                           f"bytes) - worth checking whether that's expected.")
        else:
            st.info("CH-31 Duplicate-request consistency check inconclusive (one or both requests "
                    "failed).")


RUNNABLE_ENVIRONMENTS = ["Kubernetes (kubectl / Chaos Mesh)", "Docker / generic Linux host",
                          "AWS (CLI / Fault Injection Simulator)", "Bare metal / VM (no orchestration)"]

CHAOS_SCRIPT_SYSTEM_PROMPT = """You are a senior SRE who writes safe, well-commented, ready-to-run \
chaos engineering scripts/manifests for a named target environment. You'll be given one chaos \
experiment (name, category, method, blast radius, abort conditions) and the user's environment. \
Produce a single runnable artifact appropriate to that environment:
- Kubernetes: prefer a Chaos Mesh YAML manifest (or a kubectl-based bash script if no Chaos Mesh \
CRD fits), scoped as narrowly as possible (label selectors, a single namespace/pod where sensible).
- Docker / generic Linux host: a bash script using common, widely-available tools (stress-ng for \
CPU/memory/IO, tc/netem for network latency/loss/partition, docker kill/pause/stop for container \
faults) with clear parameters at the top.
- AWS: an AWS CLI script or an AWS Fault Injection Simulator (FIS) experiment template JSON, \
whichever fits the experiment better.
- Bare metal/VM: a bash script using standard Linux tools only (no cloud/orchestrator assumed).

Rules: always include a comment block at the top stating the blast radius and abort conditions \
verbatim from the input, and a comment reminding the operator this only runs against infrastructure \
they own or are authorized to test. Keep it minimal and focused on this ONE experiment - don't \
combine multiple faults. If the experiment is a people/process drill (no infrastructure fault to \
inject), instead output a short numbered facilitation checklist as comments, not a script.

Return ONLY the script/manifest text itself (as it should be saved to a file) - no markdown fences, \
no prose before or after."""


def _render_run_script_tab():
    st.caption("For the experiments above that Scout can't safely run itself (most of them need "
               "real access to your infrastructure - a Kubernetes cluster, a cloud account, a host "
               "you can SSH into), get a ready-to-run script or manifest instead. Scout does not "
               "execute anything here - you copy this and run it yourself, in an environment you "
               "own or are authorized to test, following the printed blast radius and abort "
               "conditions.")
    exp_label = st.selectbox(
        "Experiment", [f"{e['id']} - {e['name']} ({e['category']})" for e in CHAOS_EXPERIMENTS],
        key="chaos_script_exp",
    )
    exp = next(e for e in CHAOS_EXPERIMENTS if exp_label.startswith(e["id"]))
    render_experiment_card(exp)
    env = st.selectbox("Your environment", RUNNABLE_ENVIRONMENTS, key="chaos_script_env")

    provider = st.session_state.get("byok_provider", "Anthropic (Claude)")
    api_key = st.session_state.get("byok_api_key", "")
    model = st.session_state.get("byok_model", "")

    if st.button("\U0001F4DC Generate runnable script", type="primary", disabled=not api_key):
        prompt = (f"Experiment: {exp['id']} {exp['name']} ({exp['category']})\n"
                  f"Method: {exp['method']}\nBlast radius: {exp['blast_radius']}\n"
                  f"Abort conditions: {exp['abort_if']}\nEnvironment: {env}")
        with st.spinner("Generating script..."):
            try:
                script = call_model_text(provider, api_key, model, CHAOS_SCRIPT_SYSTEM_PROMPT,
                                          [{"type": "text", "text": prompt}])
                st.session_state["chaos_script"] = {"exp_id": exp["id"], "env": env, "text": script}
                auth.log_usage(st.session_state["auth_email"], "chaos_script_generated", exp["id"])
            except Exception as e:
                st.error(f"Could not generate a script: {e}")
    elif not api_key:
        st.caption("Add an API key under Settings to enable this.")

    script_state = st.session_state.get("chaos_script")
    if script_state and script_state.get("exp_id") == exp["id"]:
        st.divider()
        st.warning("Scout has not run this and cannot verify it against your specific environment - "
                   "review it carefully before running, and only run it somewhere you own or are "
                   "authorized to test.")
        st.code(script_state["text"], language="yaml" if "kubernetes" in env.lower() else "bash")
        ext = ".yaml" if "kubernetes" in env.lower() else ".sh"
        st.download_button("\U0001F4E5 Download script", script_state["text"],
                            file_name=f"scout_chaos_{exp['id'].lower()}{ext}",
                            mime="text/plain", key="chaos_script_download")


def render_chaos_page():
    st.markdown('<div class="tcs-section tcs-page-title">\U0001F300 Chaos Testing</div>', unsafe_allow_html=True)
    tab_lib, tab_plan, tab_probe, tab_run = st.tabs([
        "\U0001F4DA Experiment Library", "\U0001F9EA Tailored Plan",
        "\U0001F50D Live Resilience Probe", "\U0001F6E0️ Get a Runnable Script",
    ])
    with tab_lib:
        _render_library_tab()
    with tab_plan:
        _render_plan_tab()
    with tab_probe:
        _render_probe_tab()
    with tab_run:
        _render_run_script_tab()
