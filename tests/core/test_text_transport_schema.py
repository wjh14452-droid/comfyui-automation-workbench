import copy
import io
import json
import urllib.error
from unittest import TestCase
from unittest.mock import MagicMock,patch

from backend.provider import ProviderFailure,RealProvider,_transport_response_format


class TextTransportTests(TestCase):
    def setUp(self):
        self.provider=RealProvider(lambda _:dict(model='mock',endpoint='https://test.invalid/v1',api_key='fixture-secret'))
        records=dict(type='array',uniqueItems=True,maxItems=2,items={'type':'string'})
        self.schema=dict(type='object',additionalProperties=False,properties={'existing_updates':records},
                         required=['existing_updates'])
        self.fmt=dict(type='json_schema',json_schema=dict(name='r52_catalog_transport',strict=True,schema=self.schema))
        self.req=dict(payload={'uniqueItems':'story data'},system='fixture',response_format=self.fmt)

    def test_catalog_duplicate_detection_remains_local(self):
        original=copy.deepcopy(self.req)
        reply=MagicMock()
        reply.__enter__.return_value=reply
        reply.headers={'Content-Type':'application/json'}
        reply.status=200
        content=json.dumps(dict(existing_updates=['LOC','LOC']))
        reply.read.return_value=json.dumps(dict(choices=[dict(finish_reason='stop',message=dict(content=content))])).encode()
        with patch('backend.provider.urllib.request.build_opener') as opener:
            opener.return_value.open.return_value=reply
            result=self.provider.dispatch(self.req)
            opener.return_value.open.assert_called_once()
            body=json.loads(opener.return_value.open.call_args.args[0].data)
        spec=body['response_format']['json_schema']
        self.assertTrue(spec['strict'])
        self.assertEqual(spec['schema']['properties']['existing_updates'],
                         dict(type='array',maxItems=2,items={'type':'string'}))
        self.assertEqual(json.loads(body['messages'][1]['content']),original['payload'])
        self.assertEqual(self.req,original)
        self.assertEqual(result['artifacts']['wire_schema_audit']['status'],'matches')
        self.assertEqual(result['artifacts']['local_schema_audit']['status'],'shape_mismatch')

    def test_nested_repair_shapes_and_literal_names(self):
        item={'type':'array','uniqueItems':True,'items':{'type':'string'}}
        self.schema['$defs']={'uniqueItems':{'anyOf':[item]}}
        self.schema['properties']['uniqueItems']={'type':'string','enum':['uniqueItems']}
        self.schema['properties']['selection']={'type':'array','items':{'properties':{'binding_refs':item}}}
        self.schema['properties']['extra']={'const':{'uniqueItems':True}}
        out=_transport_response_format(self.fmt)
        cleaned=out['json_schema']['schema']
        self.assertNotIn('uniqueItems',cleaned['$defs']['uniqueItems']['anyOf'][0])
        self.assertNotIn('uniqueItems',cleaned['properties']['selection']['items']['properties']['binding_refs'])
        self.assertTrue(cleaned['properties']['extra']['const']['uniqueItems'])
        self.assertEqual(cleaned['properties']['uniqueItems']['enum'],['uniqueItems'])
        self.assertIs(_transport_response_format(out),out)
        self.assertTrue(item['uniqueItems'])
        simple={'type':'json_object'}
        self.assertIs(_transport_response_format(simple),simple)

    def test_parameter_rejection_is_not_a_transient_error_or_a_content_failure(self):
        for status,param,category in ((400,'response_format','response_schema_rejected'),
                (400,'model','http_error'),(403,'response_format','authentication_or_permission')):
            with self.subTest(status=status,param=param),patch('backend.provider.urllib.request.build_opener') as opener:
                wire=json.dumps(dict(error=dict(param=param,message="unsupported uniqueItems fixture-secret")))
                opener.return_value.open.side_effect=urllib.error.HTTPError(
                    'https://test.invalid',status,'mock',{},io.BytesIO(wire.encode()))
                with self.assertRaises(ProviderFailure) as error:
                    self.provider.dispatch(self.req)
                opener.return_value.open.assert_called_once()
                failure=error.exception
                self.assertEqual(failure.artifacts['diagnostic']['category'],category)
                self.assertNotIn('fixture-secret',str(failure))
                if category=='response_schema_rejected':
                    self.assertIn('uniqueItems',str(failure))
                    self.assertIn('HTTP 400',str(failure))
                    self.assertFalse(failure.unknown)
