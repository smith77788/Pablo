"""The owner dashboard must not confuse failed reads with an empty workspace."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.asyncio
async def test_signed_analytics_reports_failed_kpi_instead_of_zero(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api
    from services.contacts_hub import legacy_crm
    from services.mini_app_auth import make_token

    key = "1:synthetic-dashboard-readiness"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    async def no_backfill(pool):
        return None
    monkeypatch.setattr(legacy_crm, "run_backfill_once", no_backfill)

    class Pool:
        fail = True
        async def fetchrow(self, query, *args):
            if "COUNT(*) AS total, COUNT(*) FILTER (WHERE is_active)" in query:
                if self.fail:
                    raise RuntimeError("synthetic read unavailable")
                return {"total": 0, "active": 0}
            if "AS new_7d" in query:
                return {"total": 0, "new_7d": 0}
            if "AS posts" in query:
                return {"total": 0, "posts": 0}
            return None
        async def fetchval(self, *args): return 0
        async def fetch(self, *args): return []
        async def execute(self, *args): return "OK"
    pool=Pool()
    app=web.Application()
    mini_app_api.setup_routes(app, pool)
    auth={"Authorization":"Bearer "+make_token(123,key)}
    path="/api/miniapp/dashboard_realtime?range=7d"
    async with TestClient(TestServer(app)) as client:
        assert (await client.get(path)).status==401
        response=await client.get(path,headers=auth)
        assert response.status==503
        assert "не загруз" in (await response.json())["error"].lower()
        pool.fail=False
        response=await client.get(path,headers=auth)
        assert response.status==200
        data=await response.json()
        assert data["total_accounts"]==0 and data["total_channels"]==0


def test_analytics_labels_match_actual_source_and_do_not_invent_missing_counts():
    if not shutil.which("node"): pytest.skip("Node needed")
    root=Path(__file__).resolve().parents[1]
    code="""
global.esc=s=>String(s??'');global.num=n=>String(n);global.window={};
const fs=require('fs');
eval(fs.readFileSync(process.argv[1],'utf8').replace(/^.use strict.;?$/m,'')+
`const html=_udRenderAnalytics({total_subscribers:14,total_channels:2,total_posts:4,total_accounts:3,growth_7d:2,top_channels:[{name:'Fixture',subscribers:4}]},'7d');
const text=udAnalyticsText({total_subscribers:14,total_channels:2,total_posts:4,total_accounts:3,growth_7d:2},'7d');
if(!html.includes('Аудитория ботов')||!html.includes('Записи операций')||!html.includes('Успешность операций')||!html.includes('по записям журнала')||!text.includes('Аудитория ботов')||_udNum(undefined)!=='—')process.exit(1);
`);
"""
    result=subprocess.run(["node","-e",code,str(root/"mini_app/screens/dashboard.js")],
                          capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stdout+result.stderr


def test_mobile_analytics_does_not_replace_error_with_empty_or_copy_stale(tmp_path):
    from services import miniapp_lazy
    if not (shutil.which("node") and os.getenv("CHROME_BIN")):
        pytest.skip("Chromium needed")
    root=Path(__file__).resolve().parents[1]
    target=tmp_path/"app"
    miniapp_lazy.build_dir(str(root/"mini_app"),str(target))
    result=subprocess.run(["node","deploy/scripts/check_dashboard_truthful_dom.mjs",str(target)],
                          cwd=root,capture_output=True,text=True,timeout=120)
    assert result.returncode==0,result.stdout+result.stderr
