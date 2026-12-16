"""Android-обёртка не отдаёт токен устройства и не открывает чужое в WebView.

Дефекты (android/):
  * `allowBackup="true"`: localStorage WebView с токеном привязки устройства
    уезжал в резервную копию (adb backup, облако, перенос на новый телефон);
  * не выключены доступ WebView к файлам и content:// — на Android 8–10 он
    включён по умолчанию (minSdk 26);
  * внутри WebView грузился любой адрес с хостом сервера при ЛЮБОЙ схеме
    (`file://<хост>/…`), а неизвестные схемы WebView пытался открыть сам.

Сборки Android в этом окружении нет, поэтому проверяется исходник; APK
собирает .github/workflows/apk.yml на каждом изменении android/.
"""
from __future__ import annotations

import pathlib
import re

ANDROID = pathlib.Path(__file__).resolve().parents[2] / "android" / "app" / "src" / "main"
MANIFEST = (ANDROID / "AndroidManifest.xml").read_text(encoding="utf-8")
ACTIVITY = (ANDROID / "java" / "app" / "infragram" / "mobile" / "MainActivity.java").read_text(
    encoding="utf-8")


def test_backup_is_disabled():
    assert 'android:allowBackup="false"' in MANIFEST
    assert 'android:dataExtractionRules="@xml/data_extraction_rules"' in MANIFEST
    rules = (ANDROID / "res" / "xml" / "data_extraction_rules.xml").read_text(encoding="utf-8")
    for section in ("cloud-backup", "device-transfer"):
        body = re.search(rf"<{section}>(.*?)</{section}>", rules, re.S).group(1)
        assert 'domain="root"' in body and 'domain="database"' in body, section


def test_webview_has_no_file_or_content_access():
    for setting in ("setAllowFileAccess", "setAllowContentAccess",
                    "setAllowFileAccessFromFileURLs", "setAllowUniversalAccessFromFileURLs"):
        assert re.search(rf"\.{setting}\(false\)", ACTIVITY), setting
    assert "MIXED_CONTENT_NEVER_ALLOW" in ACTIVITY


def test_only_https_on_the_app_host_loads_inside():
    body = ACTIVITY[ACTIVITY.index("shouldOverrideUrlLoading"):]
    body = body[:body.index("getOnBackPressedDispatcher")]
    inside = re.search(r"if \((.*?)\)\s*\{\s*return false;", body, re.S)
    assert inside, "не найдено условие загрузки внутри WebView"
    assert '"https".equals(scheme)' in inside.group(1)
    assert "host" in inside.group(1) and "appHost" in inside.group(1)
    assert body.count("return false;") == 1, "есть второй путь загрузки внутри WebView"
