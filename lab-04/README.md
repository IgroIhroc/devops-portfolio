# Лабораторна робота 4 — Безперервна інтеграція

- [Форк Wish List API](https://github.com/IgroIhroc/withlist-api)
- [Форк Wish List UI](https://github.com/IgroIhroc/wishlist-ui)

## Внесок

Робота виконана індивідуально за допомогою AI-асистента. В API налаштовано локальний запуск PostgreSQL, Redis і FastAPI, додано Ruff, перевірку `/health` та інтеграційний тест, який читає список бажань із PostgreSQL через HTTP. У UI налаштовано ESLint, перевірку типів через `vue-tsc` і збірку Vite з публікацією `dist` як артефакту GitHub Actions.

Для `main` в обох форках налаштовано обов’язкові перевірки. На окремих pull request’ах відтворено блокування злиття через помилку лінтера, виправлення та успішний прогін. Час прогонів і знімки є у звітах кожного форка.

| Репозиторій | Реалізація | Перевірка захисту `main` | Докази та вимірювання |
| --- | --- | --- | --- |
| API | [PR #1](https://github.com/IgroIhroc/withlist-api/pull/1) | [PR #2](https://github.com/IgroIhroc/withlist-api/pull/2) | [Звіт API](https://github.com/IgroIhroc/withlist-api/blob/main/docs/checks.md) |
| UI | [PR #1](https://github.com/IgroIhroc/wishlist-ui/pull/1) | [PR #2](https://github.com/IgroIhroc/wishlist-ui/pull/2) | [Звіт UI](https://github.com/IgroIhroc/wishlist-ui/blob/main/docs/checks.md) |

Для спільного запуску додано сервіс `ui` до Docker Compose та відтворювану збірку його образу. [PR Compose](https://github.com/IgroIhroc/withlist-api/pull/3) · [PR образу UI](https://github.com/IgroIhroc/wishlist-ui/pull/3)

## Локальний запуск у Windows

Потрібні Git і запущений Docker Desktop із Docker Compose V2. Команди нижче виконуються з PowerShell. Порти `5432`, `6379`, `8000` і `5173` мають бути вільними.

### 1. Запустити обидва застосунки в Docker

```powershell
git clone https://github.com/IgroIhroc/withlist-api.git
git clone https://github.com/IgroIhroc/wishlist-ui.git
Set-Location withlist-api

if (-not (Test-Path -LiteralPath .env)) {
    $dbPassword = [guid]::NewGuid().ToString('N')
    $jwtSecret = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
    $config = Get-Content -Raw -LiteralPath .env.example
    $config = $config.Replace('replace-with-local-db-password', $dbPassword)
    $config = $config.Replace('replace-with-local-jwt-secret', $jwtSecret)
    Set-Content -LiteralPath .env -Value $config -Encoding utf8
}

docker compose --project-name wishlist-lab04 --profile ui up --build --wait
docker compose --project-name wishlist-lab04 --profile ui ps
Invoke-RestMethod http://localhost:8000/health
```

У Docker Desktop під проєктом `wishlist-lab04` мають з’явитися чотири сервіси. `api` і `ui` — контейнери застосунків, `postgres` і `redis` — їхні залежності. У відповіді `/health` поля `status` і `redis` мають бути `healthy`. [Swagger UI](http://localhost:8000/docs)

Compose збирає UI з сусідньої папки `wishlist-ui`. Якщо вона лежить деінде, у `.env` API задай її шлях змінною `WISHLIST_UI_DIR`.

### 2. Переконатися, що UI отримує дані з API

1. Відкрий [Wish List UI](http://localhost:5173/register) і створи тестовий обліковий запис із довільною унікальною адресою в домені `example.com`. Увійди із цими даними.
2. На сторінці списків створи список із назвою `Перевірка Lab 04`. Перейди на `/wishlists` і перезавантаж сторінку. Список має залишитися видимим після нового запиту.
3. У DevTools на вкладці Network перевір, що `GET http://localhost:8000/wishlists` має статус `200`, а у відповіді є `Перевірка Lab 04`. Ту саму відповідь можна перевірити в окремому терміналі.

```powershell
Invoke-RestMethod http://localhost:8000/wishlists |
    Where-Object title -eq 'Перевірка Lab 04' |
    Select-Object id, title, owner_name
```

Щоб зупинити всі чотири контейнери, виконай команду з папки `withlist-api`. Записи залишаться в томі PostgreSQL для повторного запуску.

```powershell
docker compose --project-name wishlist-lab04 --profile ui down
```
