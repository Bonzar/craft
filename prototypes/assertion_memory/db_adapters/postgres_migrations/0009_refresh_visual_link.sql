-- Publish the exact native support edge with the owned refresh receipt.
CREATE FUNCTION @schema@.publish_private_refresh_with_link(
 parent text,generation bigint,owner_token text,expected_parent text,expected_child text,expected_cause text,
 fingerprint_wire text,payload_wire text,frontier_wire text,changed boolean,material_wire text,edge_wire text
) RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE answer text; source_doc jsonb; child_doc jsonb; edge jsonb; material jsonb; edge_id text;
BEGIN
 IF material_wire IS NULL OR edge_wire IS NULL OR length(material_wire)>12000 OR length(edge_wire)>12000
 THEN RETURN 'denied'; END IF;
 source_doc:=payload_wire::jsonb; child_doc:=expected_child::jsonb; edge:=edge_wire::jsonb;
 material:=jsonb_build_object('source_id',parent,'source_version',source_doc->'version',
    'target_id',child_doc->>'id','target_version',child_doc->'version',
    'meaning','Thought rests on this reviewed evidence.','source_span',NULL,
    'target_span',source_doc->'bases'->0->'span','metadata',jsonb_build_object('kind','verified_thought_support'));
 edge_id:='thought-link-'||encode(sha256(convert_to(material_wire,'UTF8')),'hex');
 IF material_wire::jsonb IS DISTINCT FROM material
    OR edge IS DISTINCT FROM material||jsonb_build_object('id',edge_id,'created_at',source_doc->>'created_at')
 THEN RETURN 'denied'; END IF;
 answer:=@schema@.publish_private_refresh(parent,generation,owner_token,expected_parent,expected_child,expected_cause,
                                        fingerprint_wire,payload_wire,frontier_wire,changed);
 IF answer<>'completed' THEN RETURN answer; END IF;
 INSERT INTO @schema@.memory_thought_links VALUES(edge_id,parent,(source_doc->>'version')::int,
     child_doc->>'id',(child_doc->>'version')::int,edge_wire);
 RETURN 'completed';
END $$;
