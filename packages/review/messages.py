"""Translate file failures at the UI boundary. Keep raw paths and traces out of dialogs."""

from __future__ import annotations

from dataclasses import dataclass
import errno
from typing import Literal
from zipfile import BadZipFile

import fitz

from packages.review.errors import UserError, space_error
from packages.review.pdfchecks import UnreadableOutput
from packages.review.revisions import SaveConflict


@dataclass(frozen=True)
class Notice:
    title: str
    message: str


def _system_code(error: Exception) -> str:
    code = getattr(error, "winerror", None)
    if isinstance(code, int):
        return f"\nWindows エラー {code}"
    number = getattr(error, "errno", None)
    return f"\nエラー番号 {number}" if isinstance(number, int) else ""


def unreadable_target(error: OSError) -> str:
    # Without a baseline we cannot grant permission to retry an overwrite.
    return ("保存先の状態を確認できませんでした。同期中の場合は同期先の外を選んでください。"
            + _system_code(error))


def save_notice(error: Exception, *, pdf: bool) -> Notice:
    target = "PDF" if pdf else "作業ファイル"
    title = f"{target}を保存できませんでした"
    if isinstance(error, UserError):
        message = str(error)
    elif isinstance(error, MemoryError):
        message = "メモリが不足しています。他のアプリケーションを閉じてから、もう一度保存してください。"
    elif isinstance(error, UnreadableOutput):
        message = ("保存先のPDFの修正済みチェックを確認できません。"
                   "パスワードやファイルの状態を確認するか、別名で保存してください。")
    elif isinstance(error, SaveConflict):
        message = ("保存先のPDFが変更されたか、別の画面で保存中です。上書きを中止しました。"
                   "内容を確認してから発行し直すか、別名で保存してください。")
    elif space_error(error):
        message = ("保存先または一時フォルダの空き容量が不足しています。"
                   "空き容量を増やしてから再試行するか、別のドライブに保存してください。")
    elif isinstance(error, (FileNotFoundError, NotADirectoryError, IsADirectoryError)):
        message = "保存先が見つかりません。フォルダやドライブの接続を確認するか、別の保存先を選んでください。"
    elif (isinstance(error, PermissionError) or getattr(error, "winerror", None) in (5, 32, 33)
          or getattr(error, "errno", None) in (errno.EACCES, errno.EPERM, errno.EROFS)):
        message = (f"保存先の{target}が他のアプリケーションで開かれているか、"
                   "書き込み権限がない可能性があります。\n"
                   "同期中の一時ファイルが使用されている場合もあります。\n"
                   "少し待って再試行するか、同期フォルダの外に別名で保存してください。")
    else:
        message = "ファイル名の長さ、保存先の空き容量や書き込み権限を確認するか、別の保存先を選んでください。"
    return Notice(title, message + _system_code(error))


def read_notice(error: Exception, *, work: bool = False) -> Notice:
    title = "作業ファイルを開けません" if work else "ファイルを開けません"
    if isinstance(error, FileNotFoundError):
        message = "ファイルが見つかりません。移動先や同期の状態を確認して、もう一度選んでください。"
    elif isinstance(error, PermissionError):
        message = "ファイルを読み取れません。他のアプリケーションを閉じ、読み取り権限を確認してください。"
    elif isinstance(error, MemoryError):
        message = "メモリが不足しています。他のアプリケーションを閉じてから、もう一度お試しください。"
    elif isinstance(error, UserError):
        # Preserve our specific validation hints (e.g. a newer format).
        message = str(error)
    elif space_error(error):
        message = "空き容量が不足しています。空き容量を増やしてから、もう一度お試しください。"
    elif work or isinstance(error, BadZipFile):
        message = ("作業ファイルが壊れているか、保存・同期が完了していない可能性があります。"
                   "元のファイルは残し、同期の完了を確認するか、別のコピーやバックアップをお試しください。")
    elif isinstance(error, fitz.FileDataError):
        message = "PDFが空か、破損している可能性があります。原稿を開けるか確認し、必要ならPDFを作り直してください。"
    else:
        message = "ファイルの形式と保存場所を確認し、もう一度お試しください。"
    return Notice(title, message)


def publish_notice(error: Exception) -> Notice:
    if isinstance(error, (UserError, UnreadableOutput, OSError)) or space_error(error):
        message = save_notice(error, pdf=True).message
    elif isinstance(error, MemoryError):
        message = "メモリが不足しています。他のアプリケーションを閉じてから、再度発行してください。"
    else:
        message = "原稿とコメントを確認し、途中保存してから再度発行してください。"
    return Notice("PDFを発行できませんでした", message)


Task = Literal["open", "work", "recover", "save", "publish"]


def task_notice(task: Task, error: Exception, *, completed: bool) -> Notice:
    """A failed callback cannot undo a replacement already committed on disk."""
    if task in ("save", "publish"):
        if completed:
            title = "作業ファイルは保存済みです" if task == "save" else "PDFは発行済みです"
            return Notice(title, "処理後に画面を更新できませんでした。保存先でファイルをご確認ください。")
        return publish_notice(error) if task == "publish" else save_notice(error, pdf=False)
    if task == "recover":
        if isinstance(error, UserError):
            message = str(error)
        elif isinstance(error, PermissionError):
            message = "バックアップの読み取り権限を確認してから、再起動してください。"
        elif isinstance(error, MemoryError):
            message = read_notice(error).message
        else:
            message = "原稿と記録を読み取れません。バックアップを残しました。"
        return Notice("バックアップを復元できません", message)
    return read_notice(error, work=task == "work")
