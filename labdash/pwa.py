"""PWA and small utility routes: web manifest, icons, service worker and QR codes."""
import json

from flask import Response, jsonify, request

from labdash import assets, qr
from labdash.push import SERVICE_WORKER


def register(app):
    @app.route("/manifest.webmanifest")
    def manifest():
        return Response(json.dumps(assets.MANIFEST), mimetype="application/manifest+json")

    @app.route("/icon.svg")
    def icon_svg():
        return Response(assets.ICON_SVG, mimetype="image/svg+xml")

    @app.route("/icon-192.png")
    def icon_192():
        return Response(assets.icon_png(192), mimetype="image/png", headers={"Cache-Control": "public, max-age=86400"})

    @app.route("/icon-512.png")
    def icon_512():
        return Response(assets.icon_png(512), mimetype="image/png", headers={"Cache-Control": "public, max-age=86400"})

    @app.route("/apple-touch-icon.png")
    def apple_icon():
        return Response(assets.icon_png(180), mimetype="image/png", headers={"Cache-Control": "public, max-age=86400"})

    @app.route("/api/qr")
    def api_qr():
        try:
            return Response(qr.svg(request.args.get("text", "")), mimetype="image/svg+xml")
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

    @app.route("/sw.js")
    def service_worker():
        return Response(SERVICE_WORKER, mimetype="text/javascript", headers={"Cache-Control": "no-cache"})
