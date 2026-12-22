"""Caller-declared release-component fingerprints, not remote attestations."""
from __future__ import annotations

import hashlib
import re

from .release_policy import PolicyError, digest, identifier, mapping, read_bytes

COMPONENTS = frozenset({"model","prompt","retrieval","agent_workflow","infrastructure","artifact"})


def validate_manifest(obj, revision):
    mapping(obj,"deployment manifest",{"schema_version","revision","components"},{"schema_version","revision","components"})
    if type(obj["schema_version"]) is not int or obj["schema_version"] != 1:
        raise PolicyError("Unsupported deployment manifest schema")
    if identifier(obj["revision"],"manifest revision") != revision:
        raise PolicyError("Deployment manifest revision does not match evaluated revision")
    components=mapping(obj["components"],"manifest components",COMPONENTS)
    if not components:
        raise PolicyError("Declare at least one release component digest")
    for value in components.values():
        if not isinstance(value,str) or not re.fullmatch(r"[0-9a-f]{64}",value):
            raise PolicyError("Deployment component digest must be lowercase SHA-256 hex")
    return {"schema_version":1,"revision":revision,"components":dict(components)}


def create_manifest(revision, files, digests):
    components={}
    for entries,is_file in ((files,True),(digests,False)):
        for item in entries:
            key,sep,value=item.partition("=")
            if not sep or not value or key not in COMPONENTS or key in components:
                raise PolicyError("Provide unique known component=path or component=sha256 entries")
            components[key]=hashlib.sha256(read_bytes(value)).hexdigest() if is_file else value.removeprefix("sha256:")
    return validate_manifest({"schema_version":1,"revision":revision,"components":components},identifier(revision,"revision"))


def record(manifest,revision):
    obj=validate_manifest(manifest,revision)
    return {**obj,"manifest_sha256":digest(obj),"source":"caller_declared"}


def verify_record(obj,revision):
    keys={"schema_version","revision","components","manifest_sha256","source"}
    mapping(obj,"baseline deployment manifest",keys,keys)
    manifest={k:obj[k] for k in ("schema_version","revision","components")}
    if record(manifest,revision)!=obj:
        raise PolicyError("Baseline deployment manifest fingerprint invalid")


def changes(old,new):
    if old is None:
        return {"status":"baseline_manifest_unavailable","components":[]}
    if new is None:
        return {"status":"candidate_manifest_unavailable","components":[]}
    a,b=old["components"],new["components"]
    rows=[]
    for key in sorted(set(a)|set(b)):
        status="added" if key not in a else "removed" if key not in b else "unchanged" if a[key]==b[key] else "changed"
        rows.append({"component":key,"status":status,"baseline_sha256":a.get(key),"candidate_sha256":b.get(key)})
    return {"status":"compared","components":rows}
