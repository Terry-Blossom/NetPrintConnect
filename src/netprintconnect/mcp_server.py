import os
from mcp.server.fastmcp import FastMCP
from .networkprint_client import upload_to_networkprint
from .security import (
    sanitize_error_message,
    validate_color_mode,
    validate_credentials_scope,
    validate_paper_size,
    validate_pin,
    validate_target,
    validate_upload_file,
)
from .seven_client import upload_to_seven

mcp = FastMCP("netprintconnect-server")


@mcp.tool()
async def upload_document_for_print(
    file_path: str,
    target: str = "all",
    paper_size: str = "A4",
    color_mode: str | None = None,
    pin: str | None = None,
    save_qr: bool = True,
    user_id: str | None = None,
    password: str | None = None
) -> str:
    """
    指定したPDF・画像等のファイルをコンビニ印刷（ネットワークプリント / ネットプリント）にヘッドレスでアップロードし、
    店舗マルチコピー機で入力する予約番号・ユーザー番号を発行します。

    :param file_path: アップロードするファイルの絶対パスまたは相対パス (PDF, JPG, PNG等)
    :param target: 対象サービス ('all': 両方, 'seven': セブン-イレブン, 'networkprint': ファミマ/ローソン等)
    :param paper_size: 用紙サイズ ('A4', 'B5', 'B4', 'A3') デフォルトは'A4'
    :param color_mode: カラー設定 ('color': カラー, 'mono': 白黒)
    :param pin: 暗証番号 (数字4桁、セブン-イレブン対応)
    :param save_qr: QRコード画像をファイルと同じディレクトリに保存するかどうか
    :param user_id: 会員ID/メールアドレス (未指定時はゲスト利用。セキュリティ上、環境変数の利用を推奨)
    :param password: 会員パスワード (セキュリティ上、環境変数の利用を推奨)
    """
    secrets = (password, pin)
    try:
        validated_target = validate_target(target)
        validated_paper = validate_paper_size(paper_size) or "A4"
        validated_color = validate_color_mode(color_mode)
        validated_pin = validate_pin(pin)
        validate_credentials_scope(validated_target, user_id, password)
        path = validate_upload_file(file_path, max_size_mb=10.0)
    except (FileNotFoundError, PermissionError, ValueError) as e:
        return f"エラー: {sanitize_error_message(str(e), secrets)}"

    results = []
    errors = []

    if validated_target in ["all", "networkprint"]:
        try:
            np_user = user_id or os.environ.get("NETWORKPRINT_USER")
            np_pass = password or os.environ.get("NETWORKPRINT_PASSWORD")
            res_np = await upload_to_networkprint(
                path,
                save_qr=save_qr,
                paper_size=validated_paper,
                color_mode=validated_color,
                user_id=np_user,
                password=np_pass,
            )
            results.append(
                f"【{res_np.service_name}】\n"
                f"・ユーザー番号: {res_np.print_code}\n"
                f"・用紙サイズ: {validated_paper}\n"
                f"・概算料金: {res_np.estimated_cost or '要確認'}\n"
                f"・有効期限: {res_np.expires_at}\n"
                f"・案内: {res_np.details}\n" +
                (f"・QRコード画像: {res_np.qr_code_path}\n" if res_np.qr_code_path else "")
            )
        except Exception as e:
            safe_err = sanitize_error_message(str(e), secrets + (os.environ.get("NETWORKPRINT_PASSWORD"),))
            errors.append(f"ネットワークプリント (ファミマ/ローソン) アップロード失敗: {safe_err}")

    if validated_target in ["all", "seven"]:
        try:
            seven_user = user_id or os.environ.get("SEVEN_USER")
            seven_pass = password or os.environ.get("SEVEN_PASSWORD")
            res_seven = await upload_to_seven(
                path,
                save_qr=save_qr,
                paper_size=validated_paper,
                color_mode=validated_color,
                pin=validated_pin,
                user_id=seven_user,
                password=seven_pass,
            )
            results.append(
                f"【{res_seven.service_name}】\n"
                f"・プリント予約番号: {res_seven.print_code}\n"
                f"・用紙サイズ: {validated_paper}\n"
                f"・ページ数: {res_seven.page_count or '1'}\n"
                f"・概算料金: {res_seven.estimated_cost or '要確認'}\n"
                f"・有効期限: {res_seven.expires_at}\n" +
                ("・暗証番号: 設定済み (****)\n" if validated_pin else "") +
                f"・案内: {res_seven.details}\n" +
                (f"・QRコード画像: {res_seven.qr_code_path}\n" if res_seven.qr_code_path else "")
            )
        except Exception as e:
            safe_err = sanitize_error_message(str(e), secrets + (os.environ.get("SEVEN_PASSWORD"),))
            errors.append(f"セブン-イレブン ネットプリント アップロード失敗: {safe_err}")

    output_lines = []
    if results:
        output_lines.append("アップロードが完了し、印刷用番号が発行されました：\n")
        output_lines.extend(results)
    if errors:
        output_lines.append("\n一部エラーが発生しました：")
        output_lines.extend(errors)

    return "\n".join(output_lines)


def run_mcp_server():
    mcp.run()


if __name__ == "__main__":
    run_mcp_server()
