"""Run with PYTHONPATH=. python tests/test_payment_provider_verification.py."""
import asyncio
import unittest
from unittest.mock import MagicMock, patch
from fastapi import HTTPException
from starlette.requests import Request
from app.routers import payments


class ProviderVerificationTests(unittest.TestCase):
    def test_real_provider_amount_field(self):
        bank={'status_code':100,'transaction_status':'Completed','transaction_amount':1000,'total_refunded_amount':0,'invoice_id':'DM-check'}
        self.assertEqual(payments._verified_provider_state(bank,'DM-check',1000),'paid')
        for change in [{'transaction_amount':999},{'transaction_amount':None},{'amount':2000},{'total_refunded_amount':1000},{'invoice_id':'DM-other'},{'currency_code':'EUR'},{'transaction_status':'pending'}]:
            with self.subTest(change=change):
                self.assertEqual(payments._verified_provider_state({**bank,**change},'DM-check',1000),'pending')

    def test_provider_unavailable_is_not_failure_or_success(self):
        with patch.object(payments,'_query_provider_invoice',side_effect=HTTPException(502,'Unavailable')):
            result=payments._status_for_invoice('DM-check',1000)
        self.assertEqual(payments._verified_provider_state(result,'DM-check',1000),'pending')
        self.assertEqual(payments._verified_provider_state({'status_code':32,'transaction_status':'Failed'},'DM-check',1000),'pending')

    def test_browser_success_cannot_override_bank(self):
        for bank,expected in [({'status_code':41,'transaction_status':'Failed'},'failed'),({'status_code':69,'transaction_status':'pending'},'pending'),({'status_code':100,'transaction_status':'Completed','transaction_amount':1000,'invoice_id':'DM-check'},'paid')]:
            with self.subTest(expected=expected):
                conn=MagicMock()
                conn.cursor.return_value.__enter__.return_value.fetchone.return_value={'amount':1000,'payload':{'items':[]}}
                request=Request({'type':'http','method':'GET','query_string':b'invoice_id=DM-check&status_code=100&payment_status=1&total=1000','headers':[]})
                with patch.object(payments,'get_db_connection',return_value=conn),patch.object(payments,'_status_for_invoice',return_value=bank),patch.object(payments,'_sync_adf_order_to_app',return_value={'ok':True}),patch.object(payments,'_sync_adf_site_order',return_value={'ok':True}) as adf,patch.object(payments,'_persist_local_commerce_order',return_value={'ok':True}) as orders:
                    response=asyncio.run(payments.halkode_return(request,invoice_id=''))
                    self.assertIn('halkode_status='+expected,response.headers['location'])
                    self.assertEqual(orders.call_count,1 if expected=='paid' else 0)
                    self.assertEqual(adf.call_count,0 if expected=='pending' else 1)
                    if adf.called:self.assertEqual(adf.call_args.args[2],'processing' if expected=='paid' else 'failed')


if __name__=='__main__':unittest.main()
