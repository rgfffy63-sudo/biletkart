// Версия для GitHub Pages: своего сервера нет.
// aiProxy — адрес общего ИИ (Cloudflare Worker, см. worker/README.md). Ключ администратора хранится там,
// поэтому пользователям ключ не нужен. Адрес воркера команды.
// apps — установщики, которые лежат рядом с сайтом. Кнопки скачивания стоят в «Настройки → Профиль».
window.BK_CONFIG = {
  apiBase: "", standalone: true, aiProxy: "https://biletkart-ai.rgfffy63.workers.dev",
  apps: { win: "Tiketto-Setup-4.1.exe", android: "Tiketto-4.1.apk" },
};
