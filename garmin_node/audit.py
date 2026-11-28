import time

def write_audit(db, action, result, source_ip=None, object_type=None, object_id=None, detail=None):
    with db.connect() as conn:
        conn.execute("INSERT INTO audit_log(occurred_at,action,source_ip,object_type,object_id,result,detail) VALUES(?,?,?,?,?,?,?)", (int(time.time()), action, source_ip, object_type, object_id, result, detail))
