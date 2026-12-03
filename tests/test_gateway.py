import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gateway as g


class GatewayTests(unittest.TestCase):
    def tearDown(self):
        g.STATE.clear()

    def test_curl_is_parsed_as_data(self):
        r=g.parse_curl("curl 'https://example.invalid/' -H 'Authorization: Bearer fake' --data-raw '{\"text\":\"$(do-not-run)\"}'")
        self.assertEqual(r['body']['text'],'$(do-not-run)')

    def test_rejects_foreign_refresh_destination(self):
        with self.assertRaises(ValueError):
            g.validate_refresh({'url':'https://example.invalid/auth/getoxsrf','headers':{'cookie':'fake'},'body':None})

    def test_rejects_images_and_forced_tools(self):
        for data in [dict(tool_choice='required',messages=[{'content':'hello'}]),
                     dict(messages=[{'content':[{'type':'image_url','image_url':{'url':'fake'}}]}])]:
            with self.subTest(data=data),self.assertRaises(ValueError):
                g.complete(data)

    def test_conversation_isolation_and_thought_filter(self):
        template={'url':g.CHAT_URL,'headers':{},'body':{'streamAssistRequest':{'session':'projects/test/sessions/old','query':{'parts':[{'text':'original'}]}}}}
        original=copy.deepcopy(template)
        g.STATE.update(chat=template,refresh=None,model='auto')
        seen=[]
        def fake_fetch(req):
            seen.append(req)
            return json.dumps({'answer':{'replies':[{'groundedContent':{'content':{'thought':True,'text':'hidden'}}},{'groundedContent':{'content':{'text':'visible'}}}]}})
        with patch.object(g,'fetch',side_effect=fake_fetch):
            answer,model=g.complete({'model':'auto','messages':[{'role':'user','content':'hello'}]})
        self.assertEqual(answer,'visible')
        self.assertEqual(seen[0]['body']['streamAssistRequest']['session'],'projects/test/sessions/-')
        self.assertEqual(template,original)

    @unittest.skipUnless(os.name=='nt','Windows DPAPI only')
    def test_dpapi_roundtrip_and_tamper_rejection(self):
        import vault
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'session.dpapi'
            value={'api_key':'synthetic-test-key','session':{'cookie':'synthetic-only'}}
            vault.save(p,value)
            self.assertNotIn(b'synthetic',p.read_bytes())
            self.assertEqual(vault.load(p),value)
            damaged=bytearray(p.read_bytes());damaged[-1]^=1;p.write_bytes(damaged)
            with self.assertRaises(OSError):
                vault.load(p)


if __name__=='__main__':
    unittest.main()
