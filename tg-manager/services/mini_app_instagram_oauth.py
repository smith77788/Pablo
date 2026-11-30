"""Явная карта OAuth-маршрутов Instagram для мини-приложения и его проверок."""
from services import instagram_oauth


def setup_routes(app, pool):
    handlers = instagram_oauth.request_handlers(pool)
    app.router.add_post("/api/miniapp/instagram/oauth/start", handlers['start'])
    app.router.add_get("/oauth/instagram/callback", handlers['callback'])
    app.router.add_post("/api/miniapp/instagram/oauth/refresh", handlers['refresh'])
