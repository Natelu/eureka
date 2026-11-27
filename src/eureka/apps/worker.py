"""Process help tasks and send pending replies for one configured installation."""
import logging
import os
import time

import psycopg

from eureka.integrations.dingtalk.reply import RobotReplies
from eureka.tasks.delivery import deliver_one, verify_one
from eureka.tasks.help_reply import process_help


def main():
    tenant = os.environ["DINGTALK_TENANT_ID"]
    installation = os.environ["DINGTALK_INSTALLATION_ID"]
    database = os.environ["DATABASE_URL"]
    sender = RobotReplies(os.environ["DINGTALK_CLIENT_ID"], os.environ["DINGTALK_CLIENT_SECRET"],
                          os.environ["DINGTALK_ROBOT_CODE"])
    while True:
        try:
            with psycopg.connect(database, connect_timeout=5) as conn:
                while True:
                    task = process_help(conn, tenant, installation)
                    sent = deliver_one(conn, tenant, installation, sender)
                    checked = verify_one(conn, tenant, installation, sender)
                    if task is None and not sent and not checked:
                        time.sleep(1)
        except psycopg.OperationalError:
            logging.error("Worker database unavailable")
            time.sleep(3)


if __name__ == "__main__":
    main()
