GRANT SELECT (tenant_id,installation_id,task_id,revision,rating,created_at)
    ON eureka_ops.reviews TO eureka_ops_read;
GRANT SELECT,INSERT ON eureka_ops.reviews TO eureka_ops_review;
GRANT SELECT ON eureka_ops.turn_info,eureka_ops.write_deliveries TO eureka_ops_read;
GRANT SELECT ON eureka_ops.failure_facts TO eureka_ops_read;
GRANT SELECT ON eureka_ops.outcomes TO eureka_ops_read;
GRANT SELECT ON eureka_ops.help_candidates TO eureka_ops_review;
GRANT INSERT ON eureka_ops.help_labels TO eureka_ops_review;
