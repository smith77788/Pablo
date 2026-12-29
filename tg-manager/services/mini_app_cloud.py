"""Telegram-облако — маршруты мини-аппа.

Вынесено из `services/mini_app_api.py`: маршруты `/api/miniapp/cloud/*` —
сводка по хранилищу, список файлов, загрузка, скачивание, удаление, папки,
корзина, действия над пачкой файлов и квота.

Файлы лежат в Telegram зашифрованными, ключ у владельца; этот файл только
разбирает запрос, скоупит по владельцу и отдаёт русские ошибки. Загрузка
читается с ПРЕДЕЛОМ в процессе чтения (`read_upload`), а не целиком в память:
объявленный, но не действующий предел однажды позволял положить шлюз мини-аппа
одним запросом.

Локальный `_read_upload` уехал вместе с ручками — других потребителей у него
нет. `_cloud_safe_name` и `_content_disposition` остались на месте: они
модульные и чистые, их импортируем.

Поведение при переносе не менялось: тела обработчиков и строки регистрации
маршрутов перенесены дословно.
"""
from __future__ import annotations

import asyncio

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты Telegram-облака на приложении мини-аппа."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _BAD_BODY, _cloud_safe_name, _content_disposition, _err,
        _get_uid, _is_admin, _json_resp, _list_limit, _list_offset, log,
        read_upload, read_upload_text, bad_body_response, UploadTooLarge,
    )

    async def _read_upload(part, max_bytes: int) -> bytes:
        """Прочитать multipart-part с жёстким лимитом (защита от OOM).

        Один источник правды — модульный `read_upload`: тот же помощник нужен
        модулям `services/mini_app_*.py`, а вложенная копия им недоступна.
        `UploadTooLarge` — наследник `ValueError`, поэтому прежние обработчики
        `except ValueError` продолжают ловить его как раньше.
        """
        return await read_upload(part, max_bytes)

    def _positive_id(value) -> int | None:
        """Id из запроса: целое, влезающее в BIGINT, иначе None."""
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            return None
        try:
            num = int(value)
        except ValueError:
            return None
        return num if 0 < num < 2 ** 63 else None

    async def cloud_status(request: web.Request) -> web.Response:
        """Доступ + квота: сколько занято/лимит, платный ли доступ, безлимит ли."""
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            from services import tg_cloud, tg_cloud_uploads
            q = await tg_cloud.get_quota(pool, uid)
            limit = await tg_cloud._effective_limit(pool, uid)
            return _json_resp({
                'access': await tg_cloud.has_access(pool, uid),
                'admin': tg_cloud._is_admin(uid),
                'used_bytes': q['used_bytes'],
                'limit_bytes': limit,          # 0 = безлимит
                'paid': q['paid'],
                # Потолок ОДНОЙ загрузки: мини-апп обязан отказать до чтения
                # файла, иначе пользователь ждёт загрузку ради отказа в конце.
                'max_upload_bytes': tg_cloud.MAX_FILE_BYTES,
                # Файл крупнее одной части едет частями, и предел у него свой.
                'part_bytes': tg_cloud_uploads.PART_SIZE,
                'max_parted_bytes': tg_cloud_uploads.max_upload_bytes(),
            })
        except Exception as exc:
            log.exception("cloud_status")
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать состояние облака.")

    async def cloud_list(request: web.Request) -> web.Response:
        """Список файлов владельца (манифест + здоровье избыточности, без содержимого)."""
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        term = ""
        if request.method == "POST":
            # Фрагмент имени — в теле, не в URL и обычных access-логах.
            try:
                payload = await request.json()
            except (ValueError, web.HTTPBadRequest):
                return _err("Неверные параметры поиска", 400)
            if not isinstance(payload, dict):
                return _err("Неверные параметры поиска", 400)
            term = payload.get("name", "")
            if not isinstance(term, str) or len(term) > 200 or "\x00" in term:
                return _err("Неверное имя для поиска", 400)
            term = term.strip()
        view = request.query.get("view", "all")
        if view not in ("all", "favorites", "trash"):
            return _err("Неизвестный раздел облака", 400)
        folder = None
        if "folder" in request.query:
            folder = _positive_id(request.query["folder"])
            if folder is None:
                return _err("Неверная папка", 400)
        try:
            from services import tg_cloud
            lim = _list_limit(request, 200, 500)
            off = _list_offset(request)
            files, total = await tg_cloud.manifest_page(pool, uid, limit=lim, offset=off, name_query=term,
                                                        view=view, folder_id=folder)
            try:
                # Диагностика копий не задерживает и не прячет список файлов.
                async with asyncio.timeout(1.5):
                    durability = await tg_cloud.manifest_durability(
                        pool, uid, [int(f['id']) for f in files])
            except Exception as exc:
                log.warning("cloud_list: здоровье копий неизвестно (%s)", type(exc).__name__)
                durability = {}
            for f in files:
                f['min_replicas'] = durability.get(int(f['id']))
                if f['min_replicas'] is not None:
                    f['target_replicas'] = tg_cloud.target_replicas()
            return _json_resp({'files': files, 'total': total,
                               'target_replicas': tg_cloud.target_replicas(),
                               'page': {'limit': lim, 'offset': off,
                                        'has_more': off + len(files) < total}})
        except Exception as exc:
            log.exception("cloud_list")
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать список файлов.")

    async def cloud_heal(request: web.Request) -> web.Response:
        """Восстановить избыточность файла (долить реплики на уцелевших хранителях)
        после бана части флота. Доступно владельцу файла."""
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            fid = int(request.match_info['file_id'])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор файла", 400)
        try:
            from services import tg_cloud
            meta = await tg_cloud.get_file(pool, uid, fid)
            if not meta or meta['status'] == 'uploading':
                return _err("файл не найден", 404)
            res = await tg_cloud.heal_file(pool, uid, fid)
            return _json_resp(res)
        except Exception as exc:
            log.exception("cloud_heal")
            return _owner_reason.response(
                exc, fallback="Не удалось починить хранилище.")

    async def cloud_upload(request: web.Request) -> web.Response:
        """Загрузить файл в облако.

        Основной путь — multipart (поле `file`): тело читается потоком, поэтому
        размер ограничивает ТОЛЬКО наш потолок. Путь JSON {name, data_b64}
        оставлен для совместимости, но у него жёсткий предел сверху: aiohttp
        буферизует такое тело целиком и рубит его на `client_max_size` (1 МБ по
        умолчанию), а base64 раздувает файл на треть — то есть через JSON не
        проходил файл крупнее ~750 КБ. Отказ при этом прилетал из aiohttp
        по-английски и превращался в «внутреннюю ошибку» на экране.
        """
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        from services import tg_cloud
        cap_mb = tg_cloud.MAX_FILE_BYTES // (1024 * 1024)
        too_big = f"файл больше предела одной загрузки ({cap_mb} МБ)"
        ctype0 = (request.headers.get('Content-Type') or '').lower()
        # JSON-путь буферизуется aiohttp целиком и рубится на client_max_size
        # (1 МБ) с английским reason. Ранний отказ по Content-Length — по-русски.
        # multipart читается потоком и живёт под своим большим пределом.
        if not ctype0.startswith('multipart/'):
            try:
                cl = int(request.headers.get('Content-Length') or 0)
            except (TypeError, ValueError):
                cl = 0
            if cl > 1024 * 1024:
                return _err(too_big, 413)
        try:
            import base64 as _b64
            ctype = (request.headers.get('Content-Type') or '').lower()
            if ctype.startswith('multipart/'):
                name, blob, got_part, folder = '', b'', False, None
                reader = await request.multipart()
                async for part in reader:
                    if part.name == 'name':
                        name = (await read_upload_text(part) or '').strip()
                    elif part.name == 'folder_id':
                        folder = _positive_id((await read_upload_text(part) or '').strip())
                    elif part.name in ('file', 'data'):
                        got_part = True
                        if not name:
                            name = (part.filename or '').strip()
                        try:
                            blob = await _read_upload(part, tg_cloud.MAX_FILE_BYTES)
                        except ValueError:
                            return _err(too_big, 413)
                if not got_part:
                    return _err("файл не приложен (ожидалось поле file)", 400)
            else:
                try:
                    d = await request.json()
                except Exception as e:
                    # aiohttp рубит тело на client_max_size ДО нашего разбора;
                    # HTTPRequestEntityTooLarge умеет превращаться в ответ с
                    # английским reason — гасим раньше и по-русски.
                    name_e = type(e).__name__
                    if name_e == "HTTPRequestEntityTooLarge" or isinstance(
                            e, web.HTTPRequestEntityTooLarge) or "body size" in str(e).lower():
                        return _err(too_big, 413)
                    return _err("не удалось разобрать запрос", 400)
                name, folder = (d.get('name') or '').strip(), None
                raw = d.get('data_b64') or ''
                try:
                    # validate=True: без него base64 молча выбрасывает всё, что не
                    # из алфавита, и битая передача превращается в укороченный
                    # файл, который проходит проверку целостности как «целый».
                    blob = _b64.b64decode(raw, validate=True)
                except Exception:
                    return _err("не удалось прочитать данные файла", 400)
            if not blob:
                return _err("файл пустой", 400)
            if len(blob) > tg_cloud.MAX_FILE_BYTES:
                return _err(too_big, 413)
            from services import tg_cloud_organizer as organizer
            same = await organizer.reuse_existing(pool, uid, blob)
            if same:
                return _json_resp({'file': same, 'duplicate': True})
            f = await tg_cloud.store_file(pool, uid, _cloud_safe_name(name), blob)
            if folder is not None:
                try:
                    await organizer.apply_action(pool, uid, "move", [int(f['id'])], folder_id=folder)
                except organizer.OrganizerError:
                    # Папку удалили, пока файл грузился. Файл сохранён, он без папки.
                    log.info("cloud_upload: папки уже нет, файл остался без папки")
            return _json_resp({'file': f})
        except tg_cloud.AccessDenied as e:
            return _err(str(e) or "нет доступа к облаку — требуется подписка", 403)
        except tg_cloud.QuotaExceeded as e:
            return _err(str(e), 413)
        except web.HTTPRequestEntityTooLarge:
            return _err(too_big, 413)
        except Exception as exc:
            if type(exc).__name__ == "HTTPRequestEntityTooLarge" or "body size" in str(exc).lower():
                return _err(too_big, 413)
            _bad = bad_body_response(request, exc)
            if _bad is not None:
                return _bad
            log.exception("cloud_upload")
            return _owner_reason.response(exc, fallback="Файл не загружен.")

    async def cloud_download(request: web.Request) -> web.StreamResponse:
        """Скачать файл или его отрезок (Range): куски читаются по одному.

        Отрезки нужны проигрывателю: он перематывает видео, не скачивая его целиком.
        """
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            fid = int(request.match_info['file_id'])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор файла", 400)
        try:
            from services import tg_cloud, tg_cloud_uploads
            meta = await tg_cloud.get_file(pool, uid, fid)
            if not meta or meta['status'] in ('uploading', 'deleting'):
                return _err("файл не найден", 404)
            size = int(meta['size_bytes'])
            try:
                span = tg_cloud_uploads.parse_range(request.headers.get("Range"), size)
            except ValueError:
                return web.Response(status=416, headers={"Content-Range": f"bytes */{size}"})
            begin, end = span or (0, size - 1)
            pieces = tg_cloud_uploads.read_range(pool, uid, fid, begin, end)
            # Первый кусок читаем ДО заголовков: пока ответ не начат, об отказе
            # можно сказать словами.
            piece = await anext(pieces, b"")
            fname = _cloud_safe_name(meta.get('name'))
            # Реальный MIME по расширению: помогает нативному загрузчику Telegram
            # назвать файл и корректно проиграть видео/аудио в предпросмотре.
            import mimetypes
            ctype = mimetypes.guess_type(fname)[0] or "application/octet-stream"
            headers = {
                "Access-Control-Allow-Origin": "*",
                "Content-Type": ctype,
                # Тип берётся из имени файла, то есть из данных пользователя —
                # nosniff не даёт браузеру передумать и исполнить содержимое.
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": _content_disposition(fname),
                "Accept-Ranges": "bytes",
                "Content-Length": str(end - begin + 1),
            }
            if span:
                headers["Content-Range"] = f"bytes {begin}-{end}/{size}"
            resp = web.StreamResponse(status=206 if span else 200, headers=headers)
        except Exception as exc:
            log.exception("cloud_download")
            return _owner_reason.response(
                exc, fallback="Файл не скачан.")
        await resp.prepare(request)
        try:
            while piece:
                await resp.write(piece)
                piece = await anext(pieces, b"")
            await resp.write_eof()
        except ConnectionError:
            pass          # человек закрыл проигрыватель или перемотал
        except Exception:
            # Заголовки ушли, сказать словами уже нельзя. Рвём соединение: иначе
            # половина файла выглядела бы скачанной целиком.
            log.exception("cloud_download: обрыв посреди файла")
            if request.transport is not None:
                request.transport.abort()
        finally:
            await pieces.aclose()
        return resp

    async def cloud_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            fid = int(request.match_info['file_id'])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор файла", 400)
        try:
            from services import tg_cloud
            ok = await tg_cloud.delete_file(pool, uid, fid)
            return _json_resp({'deleted': bool(ok)})
        except Exception as exc:
            log.exception("cloud_delete")
            return _owner_reason.response(
                exc, fallback="Файл не удалён.")

    async def _organize(request: web.Request, work) -> web.Response:
        """Общая рамка ручек порядка: вход, разбор тела, русский отказ."""
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        from services import tg_cloud, tg_cloud_organizer as organizer
        body: dict = {}
        if request.method == "POST":
            try:
                body = await request.json()
            except (ValueError, web.HTTPBadRequest):
                return _err(_BAD_BODY, 400)
            if not isinstance(body, dict):
                return _err(_BAD_BODY, 400)
        folder_id = None
        if "folder_id" in request.match_info:
            folder_id = _positive_id(request.match_info["folder_id"])
            if folder_id is None:
                return _err("Неверная папка", 400)
        try:
            return _json_resp(await work(organizer, uid, body, folder_id))
        except organizer.OrganizerError as e:
            return _err(str(e), e.status)
        except tg_cloud.AccessDenied as e:
            return _err(str(e), 403)
        except tg_cloud.QuotaExceeded as e:
            return _err(str(e), 413)
        except Exception as exc:
            log.exception("cloud organizer")
            return _owner_reason.response(
                exc, fallback="Действие с папками и файлами облака не выполнено.")

    async def cloud_folders(request: web.Request) -> web.Response:
        """Папки со счётчиками, избранное и корзина."""
        async def work(org, uid, _body, _folder):
            from services import tg_cloud_uploads
            return {**await org.overview(pool, uid),
                    'uploads': await tg_cloud_uploads.active(pool, uid)}
        return await _organize(request, work)

    async def cloud_folder_create(request: web.Request) -> web.Response:
        async def work(org, uid, body, _folder):
            return {'folder': await org.create_folder(pool, uid, body.get('name'))}
        return await _organize(request, work)

    async def cloud_folder_rename(request: web.Request) -> web.Response:
        async def work(org, uid, body, folder):
            return {'folder': await org.rename_folder(pool, uid, folder, body.get('name'))}
        return await _organize(request, work)

    async def cloud_folder_delete(request: web.Request) -> web.Response:
        """Удалить папку; файлы остаются в облаке без папки."""
        async def work(org, uid, _body, folder):
            await org.delete_folder(pool, uid, folder)
            return {'deleted': True}
        return await _organize(request, work)

    async def cloud_files_action(request: web.Request) -> web.Response:
        """Действие над пачкой: в корзину, вернуть, в папку, избранное, имя, очистка."""
        async def work(org, uid, body, _folder):
            action = body.get('action')
            if action == 'empty_trash':
                return await org.empty_trash(pool, uid)
            raw = body.get('ids')
            ids = [_positive_id(x) for x in raw] if isinstance(raw, list) else []
            if not ids or None in ids:
                raise org.OrganizerError("Не выбраны файлы")
            if action == 'rename':
                if len(ids) != 1:
                    raise org.OrganizerError("Переименовать можно один файл за раз")
                return {'changed': 1,
                        'file': await org.rename_file(pool, uid, ids[0], body.get('name'))}
            target = body.get('folder_id')
            if target is not None:
                target = _positive_id(target)
                if target is None:
                    raise org.OrganizerError("Неверная папка")
            return {'changed': await org.apply_action(
                pool, uid, str(action or ''), sorted(set(ids)), folder_id=target)}
        return await _organize(request, work)

    async def cloud_upload_start(request: web.Request) -> web.Response:
        """Начать загрузку частями или продолжить начатую."""
        async def work(org, uid, body, _folder):
            from services import tg_cloud_uploads
            size, key = _positive_id(body.get('size')), body.get('key')
            if size is None:
                raise org.OrganizerError("Файл пустой")
            if not isinstance(key, str) or not key or len(key) > 400 or "\x00" in key:
                raise org.OrganizerError("Неверное описание файла")
            name = body.get('name')
            return await tg_cloud_uploads.start(
                pool, uid, _cloud_safe_name(name if isinstance(name, str) else ''), size, key)
        return await _organize(request, work)

    async def cloud_upload_part(request: web.Request) -> web.Response:
        """Одна часть файла (multipart, поле `file`)."""
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        fid = _positive_id(request.match_info['upload_id'])
        try:
            num = int(request.match_info['part'])
        except ValueError:
            num = -1
        if fid is None or not 0 <= num < 2 ** 31:
            return _err("Неверный номер части", 400)
        if not (request.content_type or '').startswith('multipart/'):
            return _err(_BAD_BODY, 400)
        from services import tg_cloud_organizer, tg_cloud_uploads
        try:
            data = None
            async for part in await request.multipart():
                if part.name == 'file':
                    data = await _read_upload(part, tg_cloud_uploads.PART_SIZE)
            if data is None:
                return _err("часть файла не приложена", 400)
            await tg_cloud_uploads.put_part(pool, uid, fid, num, data)
            return _json_resp({'received': num})
        except tg_cloud_organizer.OrganizerError as e:
            return _err(str(e), e.status)
        except UploadTooLarge:
            return _err("Часть файла больше положенного", 413)
        except Exception as exc:
            log.exception("cloud_upload_part")
            return _owner_reason.response(exc, fallback="Часть файла не загружена.")

    async def cloud_upload_finish(request: web.Request) -> web.Response:
        async def work(org, uid, body, _folder):
            from services import tg_cloud_uploads
            fid = _positive_id(request.match_info['upload_id'])
            if fid is None:
                raise org.OrganizerError("Загрузка не найдена", 404)
            f = await tg_cloud_uploads.finish(pool, uid, fid)
            if f.pop('duplicate', False):
                return {'file': f, 'duplicate': True}
            folder = _positive_id(body.get('folder_id'))
            if folder is not None:
                try:
                    await org.apply_action(pool, uid, "move", [fid], folder_id=folder)
                except org.OrganizerError:
                    log.info("cloud_upload_finish: папки уже нет, файл остался без папки")
            return {'file': f}
        return await _organize(request, work)

    async def cloud_upload_cancel(request: web.Request) -> web.Response:
        async def work(org, uid, _body, _folder):
            from services import tg_cloud_uploads
            fid = _positive_id(request.match_info['upload_id'])
            if fid is None:
                raise org.OrganizerError("Загрузка не найдена", 404)
            await tg_cloud_uploads.cancel(pool, uid, fid)
            return {'cancelled': True}
        return await _organize(request, work)

    async def cloud_set_paid(request: web.Request) -> web.Response:
        """Выдать/снять платный доступ к облаку другому пользователю. Только
        владелец платформы (админ)."""
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            from services import tg_cloud
            if not tg_cloud._is_admin(uid):
                return _err("только владелец платформы может выдавать доступ", 403)
            d = await request.json()
            target = int(d.get('owner_id') or 0)
            if not target:
                return _err("Укажите владельца", 400)
            lim = d.get('limit_bytes')
            q = await tg_cloud.set_paid(pool, target, bool(d.get('paid', True)),
                                        limit_bytes=(int(lim) if lim else None))
            return _json_resp({'quota': q})
        except Exception as exc:
            log.exception("cloud_set_paid")
            return _owner_reason.response(
                exc, fallback="Не удалось изменить тариф.")

    app.router.add_get("/api/miniapp/cloud/status", cloud_status)
    app.router.add_get("/api/miniapp/cloud/files", cloud_list)
    app.router.add_post("/api/miniapp/cloud/files", cloud_list)
    app.router.add_post("/api/miniapp/cloud/files/action", cloud_files_action)
    app.router.add_get("/api/miniapp/cloud/folders", cloud_folders)
    app.router.add_post("/api/miniapp/cloud/folders", cloud_folder_create)
    app.router.add_post("/api/miniapp/cloud/folders/{folder_id}", cloud_folder_rename)
    app.router.add_post("/api/miniapp/cloud/folders/{folder_id}/delete", cloud_folder_delete)
    app.router.add_post("/api/miniapp/cloud/uploads", cloud_upload_start)
    app.router.add_post("/api/miniapp/cloud/uploads/{upload_id}/parts/{part}", cloud_upload_part)
    app.router.add_post("/api/miniapp/cloud/uploads/{upload_id}/finish", cloud_upload_finish)
    app.router.add_post("/api/miniapp/cloud/uploads/{upload_id}/cancel", cloud_upload_cancel)
    app.router.add_post("/api/miniapp/cloud/upload", cloud_upload)
    app.router.add_get("/api/miniapp/cloud/file/{file_id}/download", cloud_download)
    app.router.add_post("/api/miniapp/cloud/file/{file_id}/delete", cloud_delete)
    app.router.add_post("/api/miniapp/cloud/file/{file_id}/heal", cloud_heal)
    app.router.add_post("/api/miniapp/cloud/set-paid", cloud_set_paid)
