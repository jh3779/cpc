import sys; sys.path.insert(0,"tests")
from test_expiry_flow import *
s, cloud, ids = approve_with_keep_added_after_the_proposal(
    lambda f: {"vol": f.add_volume(tags=MADE | {"expires": YESTERDAY}, age=D(days=1), data_manifest=MANIFEST)}, add_keep=True)
print({k:(v.outcome,v.code) for k,v in s.results.items()}, [ (e.get("event"),e.get("resource_id")) if isinstance(e,dict) else e for e in s.pipeline.audit.entries][:12])
