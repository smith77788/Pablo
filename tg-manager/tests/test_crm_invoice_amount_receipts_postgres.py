"""Read-only invoice provenance in the customer workspace (synthetic PostgreSQL)."""
from __future__ import annotations

import asyncio
import os

import pytest

DSN=os.getenv('INFRAGRAM_TEST_DSN','')
pytestmark=pytest.mark.skipif(not DSN,reason='requires disposable PostgreSQL')


def test_invoice_nominal_amount_and_currency_are_distinct_from_order_value():
    import asyncpg
    from services import customer_orders as C
    owner, other, peer, stranger=9938411,9938412,9938413,9938414

    async def run():
        pool=await asyncpg.create_pool(DSN,min_size=1,max_size=3)
        try:
            for uid,pid,total,currency,amount,inv_currency,status in (
                (owner,peer,2200,'UAH',70,'XTR','new'),
                (owner,peer,3000,'UAH',3000,'UAH','new'),
                (owner,peer,1000,'USD',None,None,'new'),
                (owner,peer,5000,'USD',99,None,'new'),
                (owner,peer,100,'USD',40,'JPY','new'),
                (owner,peer,100,'USD',12345,'KWD','new'),
                (owner,peer,100,'USD',0,'USD','new'),
                (owner,peer,100,'USD',-5,'USD','new'),
                (owner,peer,100,'USD',10,'   ','new'),
                (owner,peer,6000,'UAH',999,'XTR','cancelled'),
                (other,peer,9000,'UAH',999,'XTR','new'),
                (owner,stranger,9000,'UAH',999,'XTR','new')):
                await pool.execute('''INSERT INTO bot_sales_orders(owner_id,bot_id,customer_chat_id,status,
                  total_cents,currency,invoice_sent_at,invoice_amount,invoice_currency)
                  VALUES($1,1,$2,$3,$4,$5,NOW()-interval '3 days',$6,$7)''',
                  uid,pid,status,total,currency,amount,inv_currency)
            d=await C.for_peer(pool,owner,peer)
            assert d['waiting_n']==9
            assert d['waiting_invoice_n']==4
            assert d['waiting_invoice_amounts']==[
                {'currency':'JPY','amount_minor':40}, {'currency':'KWD','amount_minor':12345},
                {'currency':'UAH','amount_minor':3000}, {'currency':'XTR','amount_minor':70}]
            assert d['waiting_money']==[{'currency':'UAH','total_cents':5200},{'currency':'USD','total_cents':6500}]
            note=C.note(d)
            assert '30 UAH' in note and '70 XTR' in note and '4 из 9' in note
            assert '999' not in note and '0.70 XTR' not in note
            assert '40 мин. ед. JPY' in note and '12 345 мин. ед. KWD' in note
            many=await C.for_peers(pool,owner,[peer,stranger])
            assert many[peer]['waiting_invoice_amounts']==d['waiting_invoice_amounts']
            assert many[stranger]['waiting_invoice_amounts']==[{'currency':'XTR','amount_minor':999}]
        finally:
            await pool.execute('DELETE FROM bot_sales_orders WHERE owner_id=ANY($1::bigint[])',[owner,other])
            await pool.close()

    asyncio.run(run())
