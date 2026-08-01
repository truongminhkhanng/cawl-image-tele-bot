# Telegram Gallery Bot

Bot Telegram cá nhân chạy bằng Docker, dùng `gallery-dl` để tải media và gửi theo mô hình producer–consumer. Mỗi file hoàn chỉnh được đưa vào queue giới hạn, upload ngay từ filesystem rồi xóa khỏi VPS. Job và cookie được tách tuyệt đối theo Telegram user ID.

> Chỉ dùng bot để tải nội dung công khai hoặc nội dung bạn có quyền truy cập và lưu trữ. Dự án không bypass DRM, paywall, CAPTCHA hay cơ chế bảo vệ quyền riêng tư.

## Kiến trúc

- `gallery-dl` chạy bằng `asyncio.create_subprocess_exec`, không qua shell. Stdout chỉ dùng sự kiện `--Print after:__GDL_FILE__{_path}`; stderr được đọc đồng thời để tránh deadlock.
- Một sender worker lấy file từ `asyncio.Queue` bounded, retry upload tối đa ba lần và xóa file sau thành công hoặc sau khi hết retry.
- Một job lỗi được thử lại tối đa ba lần sau lượt đầu, mặc định cách 15 giây. Queue được drain và thư mục lượt cũ được xóa trước mỗi retry; file Telegram đã xác nhận thành công được dedupe để không gửi trùng.
- Mỗi user có một job đang chạy và hàng đợi FIFO giới hạn; semaphore giới hạn tổng số gallery-dl process.
- URL được chặn SSRF trước và sau DNS resolution. Path output được resolve và bắt buộc nằm trong job directory.
- Cookie Netscape được kiểm tra, ghi atomic và đặt permission `0600` tại `data/cookies/<user_id>/`.

## Yêu cầu VPS

- Docker Engine phiên bản còn được hỗ trợ.
- Docker Compose v2 (`docker compose`).
- Khuyến nghị tối thiểu 2 GB dung lượng trống ngoài dung lượng media dự kiến.

Không cần domain, reverse proxy hay port public vì bot dùng long polling.

## Tạo bot và lấy ID

1. Mở Telegram, nhắn `@BotFather`, chạy `/newbot`, đặt tên và lưu token.
2. Lấy Telegram user ID bằng bot uy tín như `@userinfobot`, hoặc gọi `getUpdates` cho bot mới sau khi tự nhắn bot. User ID là số nguyên, không phải username.
3. Không chia sẻ bot token hoặc cookie. Nếu token lộ, dùng BotFather để revoke ngay.

## Cài đặt nhanh

```bash
git clone <URL_REPOSITORY> telegram-gallery-bot
cd telegram-gallery-bot
cp .env.example .env
nano .env
```

Điền ít nhất:

```env
BOT_TOKEN=123456:token_do_botfather_cap
ALLOWED_USER_IDS=123456789
```

Nhiều user ID được phân cách bằng dấu phẩy:

```env
ALLOWED_USER_IDS=123456789,987654321
```

Khởi chạy:

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f bot
```

Compose không publish port, bật `no-new-privileges`, root filesystem read-only và chạy container bằng user không phải root. Chỉ `/data` và `/tmp` có quyền ghi.

## Sử dụng

- Gửi một URL HTTP/HTTPS trong mỗi tin nhắn. URL bài đăng được chuyển nguyên vẹn cho gallery-dl nên không tự đổi thành URL profile.
- `/status`: số file tải/gửi/lỗi, queue và dung lượng tạm.
- `/cancel`: terminate gallery-dl, kill sau tối đa 5 giây nếu cần, dừng sender và xóa job.
- `/queue`: xem URL đang chạy và các URL đang chờ.
- `/clearqueue`: xóa toàn bộ URL đang chờ, không ảnh hưởng job hiện tại.
- `/cookies`: chỉ xem nền tảng, kích thước và thời gian cập nhật; không xem nội dung.
- `/deletecookie instagram|facebook|twitter`: xóa cookie tương ứng.
- `/cleanup`: dọn job cũ/bỏ dở của chính user, không đụng cookie hoặc job đang chạy.

User ngoài `ALLOWED_USER_IDS` không thể chạy job hoặc upload cookie.
Hàng đợi được giữ trong RAM và sẽ được xóa khi container restart; URL được kiểm tra an toàn lại ngay trước khi bắt đầu tải.

## Cookie Netscape

Cookie là dữ liệu đăng nhập cực kỳ nhạy cảm: người có file có thể chiếm phiên đăng nhập. Chỉ dùng session của tài khoản do bạn sở hữu, gửi cookie trong chat riêng với bot, bảo vệ backup và xóa cookie khi không cần.

Xuất cookie ở định dạng Mozilla/Netscape `cookies.txt` bằng tính năng export của trình duyệt hoặc extension mã nguồn/nhà phát hành mà bạn tin tưởng. Kiểm tra file có các dòng tab-separated gồm 7 trường; bot không yêu cầu header nếu dòng cookie hợp lệ. Không dùng file JSON.

Gửi document với đúng một trong các tên:

- `ig.txt` hoặc `instagram.txt`
- `fb.txt` hoặc `facebook.txt`
- `x.txt` hoặc `twitter.txt`

Bot chuẩn hóa tên, lưu riêng theo user ID, ghi atomic với permission `0600`, không log hay gửi lại nội dung. Mặc định file tối đa 2 MB (`COOKIE_MAX_SIZE_MB`).

Compose lưu `/data` trong named volume `telegram-gallery-bot-data`, nhờ vậy user non-root trong container có quyền ghi ngay lần chạy đầu. Backup cookie ra thư mục dự án trên VPS rồi nén:

```bash
mkdir -p data
docker compose cp bot:/data/cookies data/
tar -czf cookies-backup.tar.gz data/cookies
chmod 600 cookies-backup.tar.gz
```

Lưu backup ở nơi mã hóa an toàn và xóa khi không còn cần.

## Cấu hình

Các biến đầy đủ nằm trong `.env.example`:

- `DOWNLOAD_SLEEP_RANGE=2-4`: gallery-dl nghỉ ngẫu nhiên 2–4 giây giữa lượt tải.
- `GALLERY_DL_RETRIES=4`: số retry nội bộ của gallery-dl; cho phép `0–20`.
- `MAX_CONCURRENT_JOBS=1`, `MAX_QUEUE_SIZE=10`: giới hạn process và backpressure.
- `MAX_QUEUED_JOBS_PER_USER=10`: số URL được chờ tối đa cho mỗi user.
- `MAX_JOB_RETRIES=3`, `JOB_RETRY_DELAY_SECONDS=15`: số lượt thử lại sau lượt đầu và thời gian chờ giữa các lượt. Retry được giới hạn tối đa 10 để tránh cấu hình nhầm làm job chạy mất kiểm soát.
- `MAX_JOB_FILES`, `MAX_JOB_TOTAL_GB`, `MIN_FREE_DISK_GB`: bảo vệ ổ đĩa.
- `STALE_JOB_HOURS=6`: xóa job cũ khi startup.
- `SEND_IMAGES_AS_DOCUMENT=true`: giữ nguyên ảnh dưới dạng document.
- `MAX_TELEGRAM_UPLOAD_MB=49`: ngưỡng an toàn khi dùng Bot API cloud.
- `PROGRESS_UPDATE_SECONDS=10`: chu kỳ edit trạng thái, tránh flood.
- `BOT_CPU_LIMIT=1.0`, `BOT_MEMORY_LIMIT=1g`: giới hạn tài nguyên container; điều chỉnh theo VPS và kích thước video.
- `GALLERY_DL_REF=master`: ref gallery-dl dùng lúc build; nên đổi thành tag/commit đã kiểm thử.

Khi dùng `compose.yaml` đi kèm, giữ `DATA_DIR=/data` vì named volume được mount tại đường dẫn này.

Config fail-fast nếu thiếu token, allowlist hoặc giá trị số sai.

## Giới hạn upload và Local Bot API Server

Bot API cloud được cấu hình mặc định ở mức 49 MB. File vượt ngưỡng được báo một lần, xóa và job tiếp tục; bot không retry vô hạn.

Nếu đã tự vận hành [Telegram Local Bot API Server](https://github.com/tdlib/telegram-bot-api), đổi:

```env
TELEGRAM_API_BASE_URL=http://telegram-bot-api:8081
MAX_TELEGRAM_UPLOAD_MB=1990
TELEGRAM_API_ID=123456
TELEGRAM_API_HASH=api_hash_cua_ban
```

`TELEGRAM_API_ID` và `TELEGRAM_API_HASH` dùng để khởi động service Local Bot API do bạn tự quản lý; bot này không hard-code và không tự truyền hai giá trị đó. Đặt service trong cùng Docker network, không expose ra Internet, và làm theo tài liệu upstream. Bot vẫn upload file qua HTTP nên service không cần đọc trực tiếp `/data` của bot.

## Pin gallery-dl

Mặc định image clone nhánh `master` mới nhất khi build. Để build lặp lại ổn định, thêm tag hoặc commit vào `.env`:

```env
GALLERY_DL_REF=<tag_hoac_commit>
```

Hoặc build trực tiếp:

```bash
docker compose build --build-arg GALLERY_DL_REF=<commit_sha>
docker compose up -d
```

Dockerfile fetch ref với depth 1 rồi cài gallery-dl từ source. Nên kiểm thử ref mới trước khi cập nhật production.

## Test

Test hoàn toàn dùng mock/local filesystem, không truy cập Instagram, Facebook hay X:

```bash
docker compose --profile test run --rm --build test
```

Khi phát triển ngoài Docker:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q
```

Trên Windows PowerShell, kích hoạt bằng `.venv\\Scripts\\Activate.ps1`.

## Update và vận hành

```bash
docker compose build --pull --no-cache
docker compose up -d
docker compose ps
docker compose logs -f bot
```

Docker json-file log được xoay vòng ở 10 MB, giữ ba file. Healthcheck xác minh app import được, `/data` ghi được và `gallery-dl --version` chạy được.

## Khắc phục sự cố

- **Cookie hết hạn / cần đăng nhập:** export cookie Netscape mới, gửi lại đúng alias. Bot không dùng username/password và không dùng cookie user khác.
- **HTTP 403:** cookie/User-Agent có thể không còn hợp lệ, nội dung bị giới hạn vùng hoặc site đổi cơ chế. Cập nhật gallery-dl và cookie; không cố bypass bảo vệ.
- **HTTP 429:** dừng retry liên tục, chờ lâu hơn và tăng `DOWNLOAD_SLEEP_RANGE`, ví dụ `4-8`.
- **Bot đang chờ retry:** `/status` hiển thị lượt hiện tại và số giây còn lại. Có thể gửi cookie mới trong thời gian chờ hoặc dùng `/cancel`; dữ liệu tải dở của lượt trước đã được xóa.
- **Unsupported URL / không có media:** kiểm tra URL trực tiếp bằng gallery-dl và danh sách extractor. Website có thể vừa thay đổi; extractor không được bảo đảm hoạt động vĩnh viễn.
- **Thiếu ổ đĩa:** dùng `/cleanup`, kiểm tra `docker system df` và volume `telegram-gallery-bot-data`; job luôn cleanup trong `finally` nhưng container/VPS bị tắt cứng có thể để lại job tới lần startup sau.
- **Bot unhealthy:** chạy `docker compose exec bot python -m app.healthcheck` và xem log. Healthcheck không gọi Telegram API.

## Checklist kiểm thử thủ công

1. User ngoài allowlist nhận thông báo bot cá nhân và không lưu được cookie.
2. Gửi cookie Netscape hợp lệ; `/cookies` hiện metadata nhưng không có nội dung; permission trên VPS là `0600`.
3. Gửi URL một bài nhiều ảnh; file đầu đến Telegram trong khi gallery-dl vẫn tải file sau.
4. Theo dõi `docker compose exec bot find /data/jobs -type f`: file biến mất sau upload và cả job directory biến mất khi hoàn tất.
5. Cookie vẫn còn sau job hoàn tất, lỗi hoặc `/cancel`.
6. Gửi URL mới khi job chạy: URL được xếp hàng; `/queue` hiển thị đúng thứ tự và tự chạy URL tiếp theo.
7. Chạy `/cancel`: subprocess dừng, status báo hủy và thư mục tạm biến mất.
8. Giả lập lỗi mạng: xác nhận bot báo lần thử, đợi 15 giây, không gửi trùng file đã thành công và dọn thư mục giữa các lượt.
9. Thử URL localhost/private IP và xác nhận bị từ chối trước khi gallery-dl chạy.
10. Thử file vượt `MAX_TELEGRAM_UPLOAD_MB`: bot báo, xóa file và tiếp tục.
11. Restart container với một job giả cũ hơn `STALE_JOB_HOURS`; startup dọn job nhưng không đụng cookie.

Website và API Telegram có thể thay đổi. Hãy theo dõi release của gallery-dl/aiogram và chạy test trước mỗi lần cập nhật.
