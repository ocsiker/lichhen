# Lịch hẹn (lichhen)

Nhập lịch hẹn trên Linux, nhận thông báo trên cả Linux và iPhone.

- **Giao diện:** chạy trong terminal, ba cột như yazi, điều khiển bằng phím vim.
- **File đính kèm:** gắn được file text, ảnh và các loại file khác vào lịch hẹn.
- **Trên Linux:** một tiến trình nhỏ chạy nền và hiện thông báo khi đến giờ.
- **Trên iPhone:** lịch hẹn được lưu vào Lịch iCloud. iPhone tự báo khi đến giờ, kể cả lúc mất mạng hoặc máy Linux đã tắt, miễn là lịch hẹn đã kịp đồng bộ về iPhone.

```
 Lịch hẹn  / Sắp tới                                             iPhone: iCloud

 Sắp tới        3 │ T6 25/12 21:30  Gọi khách   30 phút │ Khám răng
 Hôm nay        1 │ T7 26/12 09:00  Khám răng    13 giờ │
 Ngày mai       1 │ T2 28/12 23:00  Họp nhóm     3 ngày │ T7 26/12/2026 09:00, còn 13 giờ
 7 ngày tới     3 │                                     │ Nhắc thêm trước 30 phút
 Sau đó         0 │                                     │
 Đã qua         0 │                                     │ File đính kèm (1)
                  │                                     │   note.txt  53 B  (đã gửi)
                  │                                     │ ──────────────────────────────
                  │                                     │ Mang theo CMND và sổ khám.

 NORMAL  a thêm  o xem  i sửa  A đính kèm  dd xóa  u hoàn tác  ? trợ giúp  2/3
```

## Yêu cầu

- Ubuntu hoặc Debian. Chương trình được viết cho i3wm.
- Python 3.8 trở lên.
- iPhone đã đăng nhập iCloud và bật đồng bộ Lịch.
- Tài khoản Apple đã bật xác thực hai yếu tố.

Trình cài đặt tự cài các gói `libnotify-bin`, `dunst` và `chafa` (để xem trước ảnh) nếu máy còn thiếu.

## Cài đặt

### 1. Cài trên Linux

Mở terminal rồi chạy lần lượt, bằng tài khoản thường, không thêm `sudo` ở đầu:

```bash
git clone https://github.com/ocsiker/lichhen.git
cd lichhen
python3 lichhen.py install
```

Nếu máy chưa có git, cài bằng `sudo apt install git`. Bạn cũng có thể chỉ tải file `lichhen.py` về rồi chạy dòng cuối trong thư mục chứa file đó.

Nếu thiếu gói, lệnh `install` sẽ gọi `sudo apt-get install` và hỏi mật khẩu của bạn. Sau đó nó:

- chép chương trình vào `~/.local/bin/lichhen`;
- thêm mục "Lịch hẹn" vào menu ứng dụng;
- thêm một dòng `exec` vào cấu hình i3 để tự chạy khi đăng nhập, và lưu cấu hình cũ thành `config.before-lichhen`;
- chạy ngay tiến trình nền.

Cài xong, chương trình không cần thư mục vừa clone nữa. Bạn nên giữ lại để cập nhật về sau.

Nếu gõ `lichhen` mà máy báo không tìm thấy lệnh, hãy đăng xuất rồi đăng nhập lại. Nếu vẫn không được, thêm dòng sau vào `~/.bashrc` rồi mở terminal mới:

```bash
export PATH="$HOME/.local/bin:$PATH"
```

### 2. Tạo mật khẩu ứng dụng của Apple

1. Mở <https://account.apple.com> và đăng nhập.
2. Vào **Sign-In and Security**, chọn **App-Specific Passwords**.
3. Tạo một mật khẩu mới, đặt tên tùy ý, ví dụ `lichhen`.
4. Chép lại mật khẩu vừa hiện ra.

Đây không phải mật khẩu chính của tài khoản Apple. Hướng dẫn của Apple: <https://support.apple.com/102654>

### 3. Kết nối với iCloud

```bash
lichhen icloud
```

Nhập email tài khoản Apple và mật khẩu ứng dụng vừa tạo. Mật khẩu không hiện ra khi gõ. Chương trình sẽ tạo một lịch riêng tên **Lịch hẹn** trong iCloud.

### 4. Kiểm tra trên iPhone

- Trong **Cài đặt**, mở phần iCloud của tài khoản và chắc chắn Lịch đang được bật.
- Trong **Cài đặt > Thông báo > Lịch**, cho phép thông báo và âm thanh.
- Mở ứng dụng **Lịch**, xem danh sách lịch và chắc chắn lịch "Lịch hẹn" đang được chọn.

### 5. Chạy thử

```bash
lichhen test
```

Linux hiện thông báo ngay. iPhone báo "Thử nhắc trên iPhone" sau khoảng 3 phút. Bạn có thể xóa lịch hẹn thử này sau đó.

## Cách dùng

### Giao diện ba cột

Gõ `lichhen` trong terminal. Bấm `?` để xem bảng phím ngay trong chương trình.

Có ba cấp, đi qua lại bằng `h` và `l` như trong yazi: **nhóm ngày**, **lịch hẹn**, **file đính kèm**. Cột giữa là cấp đang dùng, cột trái là cấp trước, cột phải là phần xem trước.

| Phím | Tác dụng |
|---|---|
| `h` `l` | Sang trái, sang phải |
| `j` `k` | Xuống, lên. Dùng được số đếm, ví dụ `3j` |
| `gg` `G` | Đầu, cuối danh sách. `5G` tới dòng 5 |
| `Ctrl-d` `Ctrl-u` | Nửa trang xuống, lên |
| `J` `K` | Cuộn phần xem trước |
| `/` rồi `n` `N` | Tìm, kết quả kế tiếp, kết quả trước |
| `a` | Thêm lịch hẹn |
| `o` | Xem toàn bộ lịch hẹn, gồm nội dung các file text. `j` `k` cuộn, `q` quay lại |
| `i` hoặc `Enter` | Sửa lịch hẹn |
| `cc` | Sửa và viết lại nội dung |
| `Space` | Đánh dấu nhiều lịch hẹn, `Esc` để bỏ đánh dấu |
| `dd` | Xóa. `3dd` xóa 3 dòng. Nếu có đánh dấu thì xóa các lịch hẹn đó |
| `A` | Chọn file đính kèm bằng yazi |
| `f` | Đính kèm file theo đường dẫn |
| `gx` | Mở link của lịch hẹn trong trình duyệt |
| `u` | Hoàn tác thêm, sửa, xóa, đính kèm và gỡ file |
| `!` | Bật, tắt báo thức trên iPhone cho lịch hẹn |
| `T` | Thử thông báo |
| `q` `:q` `ZZ` | Thoát |

Lịch đã qua nằm trong nhóm **Đã qua**. Phím `u` chỉ hoàn tác được những việc làm từ lúc mở chương trình. Thoát chương trình không làm mất thông báo, vì tiến trình nền vẫn chạy.

### File đính kèm

Chọn một lịch hẹn rồi bấm `A` để chọn file bằng yazi, chọn được nhiều file một lúc. Nếu máy không có yazi, bấm `f`, gõ đường dẫn và bấm `Enter`. Phím `Tab` điền nốt tên file.

Bấm `l` để vào danh sách file của lịch hẹn. Ở đó:

- cột phải hiện nội dung file text hoặc ảnh;
- `o` hoặc `Enter` mở file bằng ứng dụng mặc định;
- `dd` gỡ file, `u` để lấy lại.

Chương trình giữ một bản sao riêng của file. Bạn sửa hoặc xóa file gốc thì bản đính kèm không đổi.

**Trên iPhone:**

- **File text:** nội dung được chép vào phần ghi chú của lịch hẹn, tối đa 8.000 ký tự, nên đọc được ngay trong ứng dụng Lịch.
- **Ảnh và file gốc:** được gửi lên iCloud dưới dạng file đính kèm của sự kiện. Nếu iCloud không nhận, file vẫn xem được trên Linux và ghi "chỉ có trên Linux".

**Nếu ảnh không gửi được sang iPhone, hãy dùng link.** Đưa ảnh lên nơi bạn hay dùng, ví dụ Google Drive hoặc album chia sẻ của iCloud Photos, rồi dán link vào ô **Link** của lịch hẹn. Link nằm trong ô URL và phần ghi chú của sự kiện, bấm vào là mở được trên iPhone.

Mỗi lịch hẹn được tối đa 20 file, tổng cộng 19 MB. [Giới hạn của iCloud](https://support.apple.com/103188) là 20 file và 20 MB cho mỗi sự kiện.

**Ảnh xem trước nét đến đâu tùy terminal.** kitty, Ghostty, WezTerm và foot hiện ảnh thật. Các terminal khác, và khi chạy trong tmux, hiện ảnh ghép từ các ô màu.

### Thêm và sửa

Bấm `a` để thêm. Có bảy ô:

1. **Nội dung**
2. **Thời gian**, ví dụ `15:30` hoặc `mai 8:00`. Ngày giờ mà chương trình hiểu được hiện ngay bên dưới.
3. **Báo thêm**, các giờ báo thêm trong cùng ngày, ví dụ `12:00 20:00`, hoặc `3 +15` để báo thêm 3 lần nữa, mỗi lần cách nhau 15 phút. Để trống nếu chỉ báo một lần.
4. **Lặp lại**, ví dụ `ngày`, `tuần` hoặc `T2 T4 T6`. Để trống nếu không lặp. Xem [Lịch lặp lại](#lịch-lặp-lại).
5. **Nhắc trước**, số phút muốn được nhắc thêm trước giờ hẹn. Để trống nếu chỉ cần báo đúng giờ.
6. **Báo thức**, gõ `x` để iPhone reo như báo thức. Để trống nếu báo bình thường. Xem [Báo thức trên iPhone](#báo-thức-trên-iphone).
7. **Link**, không bắt buộc. Nhiều link thì cách nhau bằng dấu cách.

Khi thêm, bạn ở sẵn chế độ insert: gõ xong một ô thì bấm `Enter` để sang ô kế, bấm `Enter` ở ô cuối để lưu.

**Quay lại ô trước:** bấm `Shift-Enter` hoặc `Shift-Tab`.

**Lưu nhanh:** bấm `Ctrl-Enter` ở bất kỳ ô nào. Chỉ cần có nội dung và thời gian là đủ, các ô khác để trống cũng được. Một số terminal, ví dụ GNOME Terminal, và tmux gửi `Ctrl-Enter` và `Shift-Enter` giống hệt `Enter`. Khi đó hãy dùng `Alt-Enter` để lưu và `Shift-Tab` để quay lại.

**Alacritty 0.13** nhận được `Ctrl-Enter` nhưng gửi `Shift-Enter` như `Enter`. Muốn dùng `Shift-Enter`, thêm đoạn này vào `~/.config/alacritty/alacritty.toml`:

```toml
[[keyboard.bindings]]
key = "Enter"
mods = "Shift"
chars = "\u001b[13;2u"
```

Khi sửa, bạn bắt đầu ở chế độ normal.

| Phím (chế độ normal) | Tác dụng |
|---|---|
| `i` `a` `I` `A` | Vào chế độ insert |
| `h` `l` `w` `b` `e` `0` `^` `$` | Di chuyển trong dòng |
| `f` `t` `F` `T` `;` `,` | Nhảy tới một ký tự |
| `d` `c` `y` | Kết hợp với phép di chuyển: `dw`, `c$`, `ciw`, `daw`, `dt,`, `2dw` |
| `x` `X` `D` `C` `s` `S` `r` `p` `P` `u` | Như trong vim |
| `j` `k` | Sang ô khác |
| `Enter` `:w` `ZZ` | Lưu |
| `q` `:q` | Đóng nếu chưa sửa gì |
| `:q!` `ZQ` | Đóng và bỏ thay đổi |

**Gõ tiếng Việt:** ô Nội dung và ô tìm kiếm có sẵn kiểu gõ Telex, không cần cài bộ gõ. Ví dụ `Khams rawng` thành "Khám răng". Bấm `Ctrl-n` để tắt khi gõ tiếng Anh hoặc khi bạn dùng bộ gõ riêng như ibus hay fcitx; chương trình nhớ lựa chọn này. Để lấy lại chữ cái đã thành dấu, gõ phím đó thêm một lần, ví dụ `tess` thành "tes".

Trong chế độ insert, `Esc` về chế độ normal, `Tab` sang ô kế, `Ctrl-w` xóa một từ và `Ctrl-u` xóa tới đầu dòng.

### Lịch lặp lại

Ghi vào ô **Lặp lại**, có dấu hay không dấu đều được. Ba ngày đầu tiên hiện ngay bên dưới để bạn kiểm tra.

| Cách ghi | Ý nghĩa |
|---|---|
| `ngày` | Hằng ngày |
| `tuần` | Hằng tuần, vào đúng thứ của lần đầu |
| `2 tuần` | Hai tuần một lần. Dùng được với ngày, tuần, tháng và năm |
| `T2 T4 T6` hoặc `T2-T6` | Các thứ trong tuần, `CN` là chủ nhật |
| `tháng` | Hằng tháng, vào đúng ngày của lần đầu |
| `tháng ngày cuối` | Ngày cuối của mỗi tháng |
| `năm` | Hằng năm |
| `tuần đến 30/6` | Lặp tới hết ngày 30/6 |

**Nhiều lần trong một ngày:** ghi giờ đầu tiên ở ô **Thời gian** và các giờ còn lại ở ô **Báo thêm**. Ví dụ uống thuốc ba lần mỗi ngày: Thời gian `8:00`, Báo thêm `12:00 20:00`, Lặp lại `ngày`. Nếu các lần cách đều nhau, ghi số lần báo thêm và khoảng cách: `3 +15` là 3 lần nữa cách 15 phút, `2 +4h` là 2 lần nữa cách 4 giờ, `2 +1h30` cũng được.

- **Nhắc trước** áp dụng cho từng lần báo. Nếu các lần quá sát nhau, ví dụ `3 +15` với nhắc trước 30 phút, thì chỉ lần đầu trong ngày được nhắc trước.
- Danh sách chỉ hiện lần kế tiếp, có dấu `↻`. Qua giờ đó, lịch tự chuyển sang lần sau.
- Sửa hoặc xóa có tác dụng với mọi lần. Chưa có cách bỏ qua riêng một lần.
- Lịch hằng tháng vào ngày 29 hoặc 30 bỏ qua tháng không có ngày đó. Lịch vào ngày 31 báo vào ngày cuối của mỗi tháng.
- Trên iPhone, mỗi giờ báo trong ngày là một sự kiện riêng. Ảnh và file gốc chỉ nằm ở sự kiện đầu tiên trong ngày.
- Nếu máy Linux tắt qua nhiều lần, khi mở lại chỉ báo lần đã lỡ gần nhất.

### Báo thức trên iPhone

Với lịch quan trọng, iPhone có thể reo như báo thức, kể cả khi đang im lặng. Có ba cách bật: gõ `x` ở ô **Báo thức**, bấm `!` trên lịch hẹn trong danh sách, hoặc thêm `--alarm` vào lệnh `lichhen add`. Khi đó tên sự kiện gửi sang iPhone có thêm ký hiệu ⏰ ở đầu.

Ứng dụng Lịch của Apple không tự reo như báo thức, nên iPhone cần một ứng dụng đọc ký hiệu này. [KeyAlarm](https://ltng.jp/keyalarm) làm được việc đó. Ứng dụng cần iOS 26 trở lên, dùng thử 30 ngày rồi mua một lần, [giá 0,99 USD](https://9to5mac.com/2026/09/05/indie-app-spotlight-keyalarm-calendar-events-into-alarms/) theo bài viết tháng 9/2026. Đây là ứng dụng của bên thứ ba, không thuộc `lichhen`.

Cài một lần:

1. Cài KeyAlarm từ App Store, cho phép đọc Lịch và đặt báo thức.
2. Thêm từ khóa `⏰`.
3. Nếu được hỏi, chọn lịch "Lịch hẹn" và đặt báo thức đúng giờ sự kiện.

iOS quyết định lúc nào KeyAlarm được chạy nền, nên lịch vừa thêm có thể chưa được đặt báo thức. Để KeyAlarm quét lại thường xuyên hơn:

1. Trên iPhone, mở **Settings → Apps → Calendar → Accounts → Fetch New Data**, bật **Push** và chọn **15 min** (KeyAlarm [khuyên chọn mức này](https://ltng.jp/keyalarm/en/guide)). Bật cả **Background App Refresh** cho KeyAlarm.
2. Trong KeyAlarm, mở **Settings → When events are slow to arrive** để xem tên hành động Shortcuts dùng để cập nhật báo thức.
3. Trong ứng dụng Shortcuts, tạo automation loại **App**, chọn các ứng dụng bạn hay dùng, chọn **Is Closed** và **Run Immediately**, rồi thêm hành động của KeyAlarm ở bước 2.

Lịch chỉ reo khi đã có trong tab **Scheduled** của KeyAlarm. Với lịch sát giờ, hãy mở tab này và kéo xuống để quét lại. Mặc định KeyAlarm đặt tối đa 30 báo thức cùng lúc. Linux vẫn báo lịch này như bình thường.

### Dùng lệnh

```bash
lichhen add "Họp nhóm" "15:30"
lichhen add "Khám răng" "28/12 9:00" --before 30   # nhắc thêm trước 30 phút
lichhen add "Nộp hồ sơ" "mai 9:00" --attach ~/form.txt --attach ~/photo.jpg
lichhen add "Họp nhóm" "mai 14:00" --link https://meet.example.com/abc
lichhen add "Học đàn" "19:00" --repeat "T2 T5"        # lặp lại mỗi thứ 2 và thứ 5
lichhen add "Uống thuốc" "8:00" --times "12:00 20:00" --repeat ngày
lichhen add "Gọi điện" "9:00" --times "3 +15"          # 9:00, 9:15, 9:30, 9:45
lichhen attach 3 ~/photo.jpg                       # đính kèm vào lịch số 3
lichhen list                                       # các lịch sắp tới
lichhen list --all                                 # gồm cả lịch đã qua
lichhen delete 3                                   # xóa lịch số 3 trong danh sách
```

Các cách ghi thời gian:

| Cách ghi | Ý nghĩa |
|---|---|
| `15:30`, `15h30` hoặc `1530` | Hôm nay, hoặc ngày mai nếu giờ đó đã qua |
| `220` | 2:20. Hai số cuối luôn là phút, dùng được cả khi có ngày: `mai 830` |
| `mai 8:00` | Ngày mai |
| `28/12 9:00` | Ngày 28/12, chuyển sang năm sau nếu ngày đó đã qua |
| `28/12/2026 9:00` | Ghi đủ ngày, tháng, năm |
| `+30` | 30 phút nữa |
| `+2h` | 2 giờ nữa |

### Mở từ rofi

Gõ `lichhen` trong rofi, ở chế độ `run` hay `drun` đều được. Một terminal mở ra với ô thêm lịch hẹn sẵn sàng để gõ. Lưu xong, danh sách hiện ra để bạn kiểm tra hoặc đính kèm file, bấm `q` để đóng. Nếu chỉ muốn xem danh sách, bấm `Esc` rồi `q` để đóng ô thêm.

Trong chế độ `run`, bạn cũng có thể gõ cả lệnh, ví dụ `lichhen add "Họp nhóm" "15:30"`. Kết quả hiện bằng thông báo, không mở terminal.

Nếu rofi `run` không thấy `lichhen`, hãy đăng xuất rồi đăng nhập lại để `~/.local/bin` có trong `PATH`.

**Gõ tiếng Việt:** trong terminal mở từ rofi, chương trình tắt bộ gõ của máy (ibus, fcitx) và bật sẵn kiểu gõ Telex riêng, để chữ hiện thẳng trong ô nhập thay vì trong một hộp nổi. Bấm `Ctrl-n` khi muốn gõ tiếng Anh. Bộ gõ ở các cửa sổ khác không bị ảnh hưởng.

**Chọn terminal:** khi cài đặt, chương trình ghi lại terminal trong biến `TERMINAL` của bạn, kể cả khi biến này chỉ nằm trong `~/.bashrc` hoặc `~/.zshrc`. Nếu không có biến này, chương trình dùng terminal mặc định của hệ thống. Khi bạn đổi `TERMINAL`, mở terminal mới rồi chạy lại:

```bash
lichhen install
```

Dòng "Terminal khi mở từ rofi" cho biết terminal nào sẽ được dùng.

### Tất cả các lệnh

| Lệnh | Tác dụng |
|---|---|
| `lichhen` | Mở danh sách lịch hẹn |
| `lichhen add` | Mở ngay ô thêm lịch hẹn |
| `lichhen add NỘI_DUNG THỜI_GIAN [--times GIỜ] [--repeat LẶP] [--before PHÚT] [--alarm] [--link URL] [--attach FILE]` | Thêm lịch hẹn |
| `lichhen attach SỐ FILE...` | Đính kèm file |
| `lichhen list [--all]` | Xem danh sách |
| `lichhen delete SỐ` | Xóa lịch hẹn |
| `lichhen test` | Thử thông báo |
| `lichhen icloud` | Kết nối với iCloud, hoặc đổi tài khoản |
| `lichhen icloud --off` | Ngắt kết nối với iCloud |
| `lichhen install` | Cài đặt |
| `lichhen uninstall` | Gỡ cài đặt |
| `lichhen daemon` | Tiến trình nền, thường được chạy tự động |

## Những điều cần biết

- **Nên thêm lịch sớm hơn giờ hẹn vài phút** để iPhone kịp đồng bộ.
- **Đồng bộ chỉ theo một chiều, từ Linux sang iPhone.** Lịch bạn thêm hoặc sửa trên iPhone không hiện trên Linux.
- **Máy Linux cần có mạng khi bạn thêm, sửa hoặc xóa lịch.** Nếu mất mạng, thay đổi được giữ lại và tự gửi khi có mạng.
- **Nếu máy Linux tắt lúc đến giờ,** lần đăng nhập sau máy sẽ báo "Đã lỡ lịch hẹn".

## Xử lý sự cố

**iCloud từ chối email hoặc mật khẩu**

Hãy dùng mật khẩu ứng dụng, không phải mật khẩu chính. Khi bạn đổi mật khẩu chính, Apple hủy mọi mật khẩu ứng dụng. Lúc đó hãy tạo mật khẩu mới rồi chạy lại `lichhen icloud`.

**Báo không tạo được lịch**

Trên iPhone, mở ứng dụng Lịch, tự thêm một lịch iCloud tên đúng là `Lịch hẹn`, rồi chạy lại `lichhen icloud`.

**iPhone không báo**

1. Mở ứng dụng Lịch và xem lịch hẹn đã có ở đó chưa.
2. Nếu chưa có, mở `lichhen` trên Linux và xem dòng lỗi màu đỏ ở gần cuối màn hình.
3. Nếu đã có, kiểm tra Cài đặt > Thông báo > Lịch, và xem iPhone có đang ở chế độ Tập trung (Focus) hay không.

**File ghi "chỉ có trên Linux"**

iCloud đã không nhận file đó. Lý do hiện ở đầu phần xem trước khi bạn chọn file. Để thử gửi lại, gỡ file bằng `dd` rồi bấm `u`.

**Không gõ được tiếng Việt**

Bấm `Ctrl-n` khi đang nhập nội dung để bật kiểu gõ Telex có sẵn. Nếu chữ bị nhân đôi hoặc sai dấu vì máy cũng đang bật bộ gõ, hãy tắt một trong hai.

**Chữ đang gõ hiện trong một hộp nổi**

Hộp này do bộ gõ của máy vẽ, vì terminal không hiện được chữ đang gõ dở. Khi mở `lichhen` từ rofi thì không gặp. Khi mở trong terminal có sẵn, hãy tắt bộ gõ của máy (thường là `Ctrl-Space`) và dùng kiểu gõ Telex của chương trình.

**Linux không hiện thông báo**

Thử lệnh sau:

```bash
notify-send "Thử" "Nội dung"
```

Nếu không thấy gì, máy chưa có chương trình hiện thông báo. Hãy cài `dunst` bằng `sudo apt install dunst`. Nếu lệnh này hiện được mà `lichhen` thì không, kiểm tra tiến trình nền:

```bash
pgrep -af "lichhen daemon"
```

Nếu không có kết quả, mở `lichhen` là tiến trình nền tự chạy lại.

**Xem nhật ký lỗi**

```bash
cat ~/.local/share/lichhen/lichhen.log
```

## Cập nhật

Trong thư mục đã clone, tải bản mới rồi chạy lại lệnh cài. Lịch hẹn và kết nối iCloud được giữ nguyên.

```bash
cd lichhen
git pull
python3 lichhen.py install
```

## Gỡ cài đặt

```bash
lichhen uninstall
```

Lệnh này không xóa dữ liệu. Để xóa hẳn mọi lịch hẹn và mật khẩu đã lưu trên máy:

```bash
rm -r ~/.local/share/lichhen ~/.config/lichhen
```

Sau đó bạn có thể thu hồi mật khẩu ứng dụng tại <https://account.apple.com> và xóa lịch "Lịch hẹn" trên iPhone.

## Dữ liệu và bảo mật

| Nơi lưu | Nội dung |
|---|---|
| `~/.local/share/lichhen/lichhen.db` | Các lịch hẹn |
| `~/.local/share/lichhen/files/` | Bản sao các file đính kèm |
| `~/.local/share/lichhen/lichhen.log` | Nhật ký lỗi |
| `~/.config/lichhen/config.json` | Email và mật khẩu ứng dụng |

Mật khẩu ứng dụng được lưu dạng chữ thường, không mã hóa, trong một file chỉ tài khoản Linux của bạn đọc được. Đừng chia sẻ file `config.json` hoặc đưa nó lên GitHub. Mật khẩu này chỉ được gửi tới máy chủ của iCloud.
