"""Install just the requested admin location. Never print the shared callback configuration."""
import json
from pathlib import Path
import subprocess
import sys
import time

cmd = ["kubectl", "--context", "kubernetes-admin@kubernetes", "-n", "eureka-dev", "--request-timeout=15s"]
resource = "eureka-edge-nginx"
zone = """map $uri $alpha_ops_client {
    default "";
    /alpha/admin/login $binary_remote_addr;
}
limit_req_zone $alpha_ops_client zone=alpha_ops_login:1m rate=12r/m;
"""
location = Path("deploy/alpha-ops-location.conf").read_text(encoding="utf-8").rstrip()+"\n"


def run(args, data=None):
    p = subprocess.run(cmd+args, input=data, capture_output=True, timeout=35)
    if p.returncode:
        raise RuntimeError("check failed: "+args[0])
    return p.stdout


def get():
    return json.loads(run(["get","configmap",resource,"-o","json"]))


def edge(*args, data=None):
    return run(["exec","-i","deployment/"+resource,"--",*args],data)


def check(text):
    edge("sh","-ec",r"""
        umask 077
        d=$(mktemp -d)
        trap 'rm -f "$d/check.conf" "$d/site.conf"; rmdir "$d"' EXIT
        cat > "$d/site.conf"
        sed "s|/etc/nginx/conf.d/\\*.conf|$d/site.conf|" /etc/nginx/nginx.conf > "$d/check.conf"
        grep -Fq "$d/site.conf" "$d/check.conf"
        nginx -t -c "$d/check.conf"
    """,data=text.encode())


def change(before, after, dry=False):
    obj = get()
    if obj["data"]["eureka.conf"] != before:
        raise RuntimeError("ConfigMap changed concurrently")
    obj["data"]["eureka.conf"] = after
    run(["replace","-f","-"]+(["--dry-run=server"] if dry else []), json.dumps(obj).encode())
    if dry:
        return
    for _ in range(50):
        if edge("cat","/etc/nginx/conf.d/eureka.conf") == after.encode():
            edge("nginx","-t")
            edge("nginx","-s","reload")
            return
        time.sleep(3)
    raise RuntimeError("projection timeout; no reload")


if __name__ == "__main__":
    mode, = sys.argv[1:]
    route, zone_name = "/alpha/admin", "alpha_ops_login"
    if mode.startswith("dev-"):
        mode = mode.removeprefix("dev-")
        route, zone_name = "/ops/admin", "dev_ops_login"
        zone = zone.replace("/alpha/admin",route).replace("alpha_ops","dev_ops")
        location = (location.replace("/alpha/admin",route).replace("alpha_ops_login",zone_name)
                    .replace("alpha-ops-oa.alpha-eureka-dev","eureka-ops-oa.eureka-dev"))
    old = get()["data"]["eureka.conf"]
    if edge("cat","/etc/nginx/conf.d/eureka.conf") != old.encode():
        raise SystemExit("Wait for current projection")
    if mode == "align-port":
        previous = location.replace("        absolute_redirect off;\n", "")
        if not old.startswith(zone) or old.count(previous) != 1:
            raise SystemExit("Unexpected admin location")
        new = old.replace(previous,location,1)
    elif mode == "rollback":
        if not old.startswith(zone) or old.count(location)!=1:
            raise SystemExit("Unrecognized gateway state")
        new = old.removeprefix(zone).replace(location,"",1)
    elif mode in ("check","apply"):
        anchor = "    location / {"
        if old.count(anchor)!=1 or route in old or zone_name in old:
            raise SystemExit("Unexpected existing route")
        new = zone+old.replace(anchor,location+anchor,1)
        assert new.removeprefix(zone).replace(location,"",1)==old
    else:
        raise SystemExit("check, apply or rollback")
    check(new)
    change(old,new,dry=True)
    print("candidate nginx -t and ConfigMap preflight passed", flush=True)
    if mode != "check":
        change(old,new)
        print("projected configuration verified and nginx reloaded")
