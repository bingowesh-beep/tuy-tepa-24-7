УК «ТУЙ-ТЕПА 24/7» — объединённый проект

В архиве:
- main.py — старый Telegram-бот + веб-сервер Mini App;
- static/index.html — русский интерфейс сайта;
- requirements.txt — зависимости.

ВАЖНО ПЕРЕД УСТАНОВКОЙ:
1. Сделайте резервную копию текущего main.py и static/index.html в GitHub.
2. Замените содержимое существующего main.py содержимым этого main.py.
3. Замените static/index.html этим файлом (папку static не удаляйте).
4. Проверьте requirements.txt: должны быть aiogram и aiohttp.
5. В Railway Variables оставьте BOT_TOKEN и ADMIN_IDS. Не отправляйте BOT_TOKEN никому.
6. Railway должен запускать команду: python main.py
7. В Railway Networking у сервиса должен быть домен, Target Port 8080.
8. В BotFather Menu Button должен быть URL корня Railway-домена.

Сайт и бот используют одну SQLite-базу tui_tepa.db. Для сохранения заявок после redeploy
на Railway нужно подключить Persistent Volume и установить DB_PATH на путь внутри тома,
например /data/tui_tepa.db, если том смонтирован в /data.

Проверено: main.py проходит проверку синтаксиса Python. Перед использованием проверьте
работу на тестовой заявке. Функция завершения из сайта сохраняет ФИО и геолокацию, если
браузер Telegram разрешит её получить. Фото после выполнения по-прежнему принимается
через старую функцию Telegram-бота.
