# Cài Kaggle Extend API / MCP

Cần **Python 3.11 trở lên** và kết nối Internet để tải thư viện Python. Cài
Codex Desktop hoặc CLI để dùng MCP. Giải nén toàn bộ ZIP trước khi chạy.

| Hệ điều hành | Cách cài |
| --- | --- |
| Windows | Mở thư mục đã giải nén và chạy `install.cmd`. |
| Linux | Mở terminal trong thư mục đã giải nén và chạy `sh install.sh`. |

Nếu máy dùng Python cũ hơn và đã có `uv`, chạy
`uv run --no-project --python 3.11 python -I install.py` để dùng Python 3.11.
Trên Debian/Ubuntu, nếu Python hệ thống báo thiếu `ensurepip`, cài
`python3-venv` bằng `sudo apt install python3-venv` rồi chạy lại. Nếu chạy trong WSL, bộ cài
dùng cấu hình của Codex chạy trong WSL. Với Codex Desktop trên Windows, chạy
`install.cmd` từ Windows.

Bộ cài tạo môi trường riêng ở `%LOCALAPPDATA%\kaggle-extend-api\venv` trên
Windows hoặc `${XDG_DATA_HOME:-~/.local/share}/kaggle-extend-api/venv` trên Linux.
MCP được thêm vào `~/.codex/config.toml` hoặc `$CODEX_HOME/config.toml` nếu đã
đặt `CODEX_HOME`. Bạn có thể xóa thư mục đã giải nén sau khi cài.

Mở chat Codex mới hoặc khởi động lại Codex. Nhắn **“Dùng Kaggle MCP để đăng
nhập tài khoản Kaggle của tôi”** và hoàn tất đăng nhập trên trình duyệt khi
được yêu cầu. OAuth dùng tài khoản của người cài và tự gia hạn access token.

## Cập nhật, trùng tên, gỡ cài đặt

- Để cập nhật, giải nén bản mới vào thư mục riêng và chạy lại bộ cài với cùng
  tùy chọn. Nếu thông báo đã có MCP `kaggle` từ một bản cài khác, dùng
  `.\install.cmd --name kaggle-extend` trên Windows hoặc
  `sh install.sh --name kaggle-extend` trên Linux. Nếu muốn thay bản cũ,
  xóa mục MCP cũ trong cài đặt Codex rồi chạy lại bộ cài với tên mặc định.
- Để ngắt kết nối, dùng `codex mcp remove kaggle` nếu có CLI, hoặc xóa mục
  `[mcp_servers.kaggle]` trong cấu hình. Dùng tên đã chọn nếu khác mặc định.
  Sau đó có thể xóa thư mục môi trường Python ở trên. Quản lý đăng xuất
  Kaggle riêng bằng `kaggle_accounts(action="logout")` trước khi gỡ nếu cần.

## Chỉ cài Python API hoặc dùng MCP client khác

Trong môi trường Python của bạn, chạy `python -m pip install <tên-file.whl>`
với wheel trong ZIP. Trên Linux có thể dùng `python3`. Đặt lệnh stdio của
client MCP thành đường dẫn tuyệt đối tới Python trong môi trường đó, với
tham số `-I -X utf8 -m kaggle_extend_api.cli mcp`.

Xem [README.md](README.md) để biết các tool, ví dụ Python API và cách làm
việc với nhiều tài khoản.
