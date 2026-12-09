"""Bounded owner queue context, not part of the private scheduler snapshot."""
from hashlib import sha256
from .thought_graph import version_node_id

def project_queue_cards(db, snapshot):
    def fields(table):
        return {row[1] for row in db.execute("PRAGMA table_info(" + table + ")")}
    query_fields = fields('memory_interactive_queries')
    work_fields = fields('memory_thought_work')
    def pin(identity, version):
        if (not isinstance(identity, str) or not identity or len(identity)>256
                or type(version) is not int or not 1<=version<=9007199254740991):
            return None
        node_id = version_node_id(identity, version)
        return node_id if len(node_id)<=2000 else None
    if not {'thought_id','version'} <= fields('memory_thought_versions'):
        versions_exist = False
    else:
        versions_exist = True
    def published(identity, version):
        node_id = pin(identity, version)
        if not versions_exist or not node_id:
            return None
        row = db.execute('SELECT 1 FROM memory_thought_versions WHERE thought_id=? AND version=?',
                         (identity,version)).fetchone()
        return node_id if row else None
    for lane in snapshot.get('queues', ()):
        for item in lane['items']:
            if lane['id']=='interactive' and {'id','arguments','request_key'} <= query_fields:
                row = db.execute("""SELECT request_key,
                    CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.query') END,
                    CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.source_thought[0]') END,
                    CASE WHEN json_valid(arguments) THEN CASE WHEN json_type(arguments,'$.source_thought[1]')='integer'
                         THEN json_extract(arguments,'$.source_thought[1]') END END
                    FROM memory_interactive_queries WHERE id=?""", (item['id'],)).fetchone()
                if not row:
                    continue
                key, question, thought, version = row
                if isinstance(question,str) and question.strip() and len(question)<=8000:
                    item['question_text'] = question
                if isinstance(key,str) and pin(thought,version):
                    prefix='capture-thought-'+sha256(f'{thought}:{version}'.encode()).hexdigest()+'-'
                    tail=key.removeprefix(prefix)
                    if key.startswith(prefix) and tail.isascii() and tail.isdecimal():
                        node_id=published(thought,version)
                        if node_id:
                            item['thought_node_id']=node_id
            elif lane['id']=='maintenance' and {'thought_id','desired_version'} <= work_fields:
                row = db.execute('SELECT desired_version FROM memory_thought_work WHERE thought_id=?',
                                 (item['id'],)).fetchone()
                if row:
                    node_id=published(item['id'],row[0])
                    if node_id:
                        item['thought_node_id']=node_id
