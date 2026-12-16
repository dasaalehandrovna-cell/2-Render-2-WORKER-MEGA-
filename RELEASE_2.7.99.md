# Pereprava 2.7.99 — hotfix упаковки Docker

Причина: в 2.7.98 mini_migration.py присутствовал в Git и ZIP, но отсутствовал в обоих allowlist (Dockerfile COPY и .dockerignore). На Render restore_preview завершался ModuleNotFoundError до изменения данных.

Добавлены оба разрешения и явный импорт функций переноса в build preflight. Обновлён тест состава изолированного runtime и правило релиза. Бизнес-логика, базы, права, ENV и Napominalka 2.7.66 без изменений. Проверка реального Docker build и Render не выполнена; совместимость реального ZIP 2.7.70.21 не подтверждена.
