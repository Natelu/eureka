GRANT CONNECT ON DATABASE eureka_v2_dev TO eureka_ops_analysis;
GRANT USAGE ON SCHEMA eureka_ops TO eureka_ops_analysis;
GRANT SELECT ON eureka_ops.events,eureka_ops.spans,eureka_ops.traces TO eureka_ops_analysis;
GRANT SELECT,INSERT,UPDATE ON eureka_ops.issue_cursor TO eureka_ops_analysis;
GRANT SELECT,INSERT,UPDATE,DELETE ON eureka_ops.issue_pending,eureka_ops.issue_hits TO eureka_ops_analysis;
GRANT SELECT ON eureka_ops.issue_hits,eureka_ops.issue_cursor TO eureka_ops_review;
GRANT SELECT,INSERT ON eureka_ops.issue_actions TO eureka_ops_review;
