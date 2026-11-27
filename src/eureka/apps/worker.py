"""Process help tasks and send pending replies for one configured installation."""
import logging
import os
import time
from functools import partial

import psycopg

from eureka.apps.oauth_callback import OAuthSettings
from eureka.identity.authorization import issue_next_authorization
from eureka.integrations.dingtalk.oauth import send_invitation
from eureka.integrations.dingtalk.reply import RobotReplies
from eureka.tasks.delivery import deliver_one, verify_one
from eureka.tasks.help_reply import process_help
from eureka.tasks.profile_check import process_profile_check


def main():
    tenant = os.environ["DINGTALK_TENANT_ID"]
    installation = os.environ["DINGTALK_INSTALLATION_ID"]
    database = os.environ["DATABASE_URL"]
    sender = RobotReplies(os.environ["DINGTALK_CLIENT_ID"], os.environ["DINGTALK_CLIENT_SECRET"],
                          os.environ["DINGTALK_ROBOT_CODE"])
    oauth = OAuthSettings.from_env()
    profile_enabled = oauth is not None and os.getenv("EUREKA_SELF_PROFILE_ENABLED") == "1"
    invite = partial(send_invitation, settings=oauth, sender=sender,
                     profile_enabled=profile_enabled) if oauth else None
    while True:
        try:
            with psycopg.connect(database, connect_timeout=5) as conn:
                while True:
                    task = process_help(conn, tenant, installation)
                    issued = oauth and issue_next_authorization(
                        conn, tenant, installation, oauth.redirect_uri, oauth.cipher.seal_state,
                    )
                    checked_profile = profile_enabled and process_profile_check(conn, tenant, installation, oauth.cipher)
                    sent = deliver_one(conn, tenant, installation, sender, invite=invite,
                                       profile_enabled=profile_enabled)
                    checked = verify_one(conn, tenant, installation, sender)
                    if task is None and not issued and not checked_profile and not sent and not checked:
                        time.sleep(1)
        except psycopg.OperationalError:
            logging.error("Worker database unavailable")
            time.sleep(3)


if __name__ == "__main__":
    main()
