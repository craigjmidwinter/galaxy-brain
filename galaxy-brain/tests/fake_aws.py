"""An in-memory stand-in for the `aws ec2` command, used as the RUNNER of AwsCliProvider in tests. It speaks the part of the CLI the adapter uses:
run-instances, terminate-instances and describe-instances (with --instance-ids and --filters), returns JSON on stdout and the CLI's error text on stderr with exit 254.

It records every call (argv and env) so the credential tests can search them, and it can be told to ECHO the environment's secrets into its output (what a
careless CLI error does) to prove the adapter scrubs them.
"""
import json


class FakeAws(object):

    def __init__(self, echo_env=False, fail=None):
        self.calls = []           # (argv, env)
        self.instances = {}       # id -> {"State": ..., "Tags": [...], "InstanceType": ..., "region": ...}
        self.echo_env = echo_env
        self.fail = fail or {}    # subcommand -> stderr text: that command exits 254 with it
        self.images = {}          # id -> {"ImageId", "State", "Tags", "Public", "CreationDate", "BlockDeviceMappings", "region"}
        self.snapshots = {}       # id -> {"SnapshotId", "Tags", "region"}
        self._n = 0
        self.consoles = {}        # instance id -> console text
        self.groups = {}          # security group id -> [IpPermissions as the CLI prints them]
        self.drop_groups = set()  # group ids describe-security-groups silently leaves out of its answer
        self.tick = 0             # advances one second per created image so "newest" is well defined

    def _leak(self, env):
        return " [env: %s]" % json.dumps(env, sort_keys=True) if self.echo_env else ""

    def __call__(self, argv, env):
        self.calls.append((list(argv), dict(env)))
        assert argv[0] == "aws" and argv[1] == "ec2", argv
        sub = argv[2]
        region = argv[argv.index("--region") + 1]
        if sub in self.fail:
            return 254, "", "An error occurred (%s) when calling the %s operation%s" % (self.fail[sub], sub, self._leak(env))
        if sub == "run-instances":
            self._n += 1
            iid = "i-%017x" % self._n
            tags = json.loads(argv[argv.index("--tag-specifications") + 1])[0]["Tags"]
            self.instances[iid] = {"State": {"Name": "running"}, "Tags": tags, "InstanceType": argv[argv.index("--instance-type") + 1],
                                   "region": region, "InstanceId": iid, "PublicDnsName": "ec2-%s.example.test" % iid, "SecurityGroups": [{"GroupId": "sg-00000001"}]}
            return 0, json.dumps({"Instances": [{"InstanceId": iid}]}), ""
        if sub == "terminate-instances":
            iid = argv[argv.index("--instance-ids") + 1]
            inst = self.instances.get(iid)
            if inst is None or inst["State"]["Name"] == "terminated":
                return 254, "", "An error occurred (InvalidInstanceID.NotFound) when calling the TerminateInstances operation: The instance ID '%s' does not exist%s" % (iid, self._leak(env))
            inst["State"] = {"Name": "terminated"}
            return 0, json.dumps({"TerminatingInstances": [{"InstanceId": iid}]}), ""
        if sub == "describe-instances":
            if "--instance-ids" in argv:
                iid = argv[argv.index("--instance-ids") + 1]
                inst = self.instances.get(iid)
                if inst is None:
                    return 254, "", "An error occurred (InvalidInstanceID.NotFound) when calling the DescribeInstances operation%s" % self._leak(env)
                found = [inst]
            else:
                found = [i for i in self.instances.values() if i["region"] == region]
                for i, a in enumerate(argv):
                    if a == "--filters":
                        for f in argv[i + 1:]:
                            if f.startswith("--"):
                                break
                            name, _, vals = f.partition(",Values=")
                            name = name[len("Name="):]
                            vals = vals.split(",")
                            if name == "instance-state-name":
                                found = [x for x in found if x["State"]["Name"] in vals]
                            elif name.startswith("tag:"):
                                key = name[4:]
                                found = [x for x in found if any(t["Key"] == key and t["Value"] in vals for t in x["Tags"])]
            return 0, json.dumps({"Reservations": [{"Instances": [{k: v for k, v in x.items() if k != "region"} for x in found]}]}), ""
        if sub == "describe-security-groups":
            rest = argv[argv.index("--group-ids") + 1:]
            ids = [a for a in rest[:next((k for k, a in enumerate(rest) if a.startswith("--")), len(rest))]]
            return 0, json.dumps({"SecurityGroups": [{"GroupId": g, "IpPermissions": self.groups.get(g, [])} for g in ids if g not in self.drop_groups]}), ""
        if sub == "stop-instances":
            iid = argv[argv.index("--instance-ids") + 1]
            inst = self.instances.get(iid)
            if inst is None:
                return 254, "", "An error occurred (InvalidInstanceID.NotFound) when calling the StopInstances operation%s" % self._leak(env)
            inst["State"] = {"Name": "stopped"}
            return 0, json.dumps({"StoppingInstances": [{"InstanceId": iid}]}), ""
        if sub == "get-console-output":
            iid = argv[argv.index("--instance-id") + 1]
            if iid not in self.instances:
                return 254, "", "An error occurred (InvalidInstanceID.NotFound) when calling the GetConsoleOutput operation%s" % self._leak(env)
            return 0, json.dumps({"InstanceId": iid, "Output": self.consoles.get(iid, "")}), ""
        if sub == "create-image":
            iid = argv[argv.index("--instance-id") + 1]
            inst = self.instances.get(iid)
            if inst is None:
                return 254, "", "An error occurred (InvalidInstanceID.NotFound) when calling the CreateImage operation%s" % self._leak(env)
            self._n += 1
            self.tick += 1
            aid, sid = "ami-%017x" % self._n, "snap-%017x" % self._n
            specs = json.loads(argv[argv.index("--tag-specifications") + 1])
            by_type = {sp["ResourceType"]: sp["Tags"] for sp in specs}
            self.images[aid] = {"ImageId": aid, "State": "available", "Tags": by_type.get("image", []), "Public": False, "region": region,
                                "CreationDate": "2026-11-30T12:%02d:%02d.000Z" % divmod(self.tick, 60), "BlockDeviceMappings": [{"Ebs": {"SnapshotId": sid}}]}
            self.snapshots[sid] = {"SnapshotId": sid, "Tags": by_type.get("snapshot", []), "region": region}
            return 0, json.dumps({"ImageId": aid}), ""
        if sub == "describe-images":
            found = [i for i in self.images.values() if i["region"] == region]
            if "--image-ids" in argv:
                aid = argv[argv.index("--image-ids") + 1]
                if aid not in self.images:
                    return 254, "", "An error occurred (InvalidAMIID.NotFound) when calling the DescribeImages operation%s" % self._leak(env)
                found = [self.images[aid]]
            for i, a in enumerate(argv):
                if a == "--filters":
                    for f in argv[i + 1:]:
                        if f.startswith("--"):
                            break
                        name, _, vals = f.partition(",Values=")
                        if name.startswith("Name=tag:"):
                            key = name[len("Name=tag:"):]
                            found = [x for x in found if any(t["Key"] == key and t["Value"] in vals.split(",") for t in x["Tags"])]
            return 0, json.dumps({"Images": [{k: v for k, v in x.items() if k != "region"} for x in found]}), ""
        if sub == "describe-image-attribute":
            aid = argv[argv.index("--image-id") + 1]
            if aid not in self.images:
                return 254, "", "An error occurred (InvalidAMIID.NotFound) when calling the DescribeImageAttribute operation%s" % self._leak(env)
            return 0, json.dumps({"ImageId": aid, "LaunchPermissions": self.images[aid].get("LaunchPermissions", [])}), ""
        if sub == "deregister-image":
            aid = argv[argv.index("--image-id") + 1]
            if aid not in self.images:
                return 254, "", "An error occurred (InvalidAMIID.NotFound) when calling the DeregisterImage operation%s" % self._leak(env)
            self.images.pop(aid)
            return 0, "", ""
        if sub == "describe-snapshots":
            sid = argv[argv.index("--snapshot-ids") + 1]
            if sid not in self.snapshots:
                return 254, "", "An error occurred (InvalidSnapshot.NotFound) when calling the DescribeSnapshots operation%s" % self._leak(env)
            return 0, json.dumps({"Snapshots": [{k: v for k, v in self.snapshots[sid].items() if k != "region"}]}), ""
        if sub == "delete-snapshot":
            sid = argv[argv.index("--snapshot-id") + 1]
            if sid not in self.snapshots:
                return 254, "", "An error occurred (InvalidSnapshot.NotFound) when calling the DeleteSnapshot operation%s" % self._leak(env)
            self.snapshots.pop(sid)
            return 0, "", ""
        return 2, "", "unknown subcommand %s" % sub
