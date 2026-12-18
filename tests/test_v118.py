"""v1.1.8：批量转换 —— 管理端不再卡「一次最多 10 个文件」。

原来三个 10 的硬上限（单次上传 10 个 / 单任务 10 个）让批量转换形同虚设：
书库里勾 11 个文件就 413。现在管理端放宽（上传 200 / 任务 2000，可用环境变量调），
分享访客（公网链接）仍然保持 10，避免一条链接把队列占满。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _testenv                                            # noqa: E402,F401

from fastapi.testclient import TestClient                  # noqa: E402

from backend import api, store                             # noqa: E402
from backend.main import app                               # noqa: E402


def _mp(name: str, data: bytes):
    return ("files", (name, data, "application/octet-stream"))


class BatchLimitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = TestClient(app)
        # 全套测试一起跑时，前面的用例可能留下了管理令牌 —— 跟着当前生效的那个走
        tok = str(store.load_settings().get("admin_token", "") or "")
        cls.hdr = {"X-Admin-Token": tok} if tok else {}

    def test_admin_limits_lifted(self):
        self.assertGreater(api.MAX_FILES_TASK, 10)
        self.assertGreater(api.MAX_FILES_UPLOAD, 10)

    def test_share_limits_stay_tight(self):
        self.assertEqual(api.SHARE_MAX_FILES_TASK, 10)
        self.assertEqual(api.SHARE_MAX_FILES_UPLOAD, 10)

    def test_admin_upload_more_than_10_files(self):
        """15 个小文本一次传，必须全部收下（以前 413）。"""
        files = [_mp(f"批量_{i}.txt", f"第{i}章\n\n正文。\n".encode()) for i in range(15)]
        r = self.c.post("/api/upload", files=files, headers=self.hdr)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(r.json()["files"]), 15)

    def test_admin_job_accepts_more_than_10_files(self):
        """单任务 12 个文件：不能再因为「超过 10 个」被 413 拦下。"""
        body = {
            "files": [{"path": f"/nonexistent/{i}.txt", "name": f"{i}.txt", "size": 1}
                      for i in range(12)],
            "target": "cbz",
            "options": {},
        }
        r = self.c.post("/api/jobs", headers=self.hdr, json=body)
        self.assertNotEqual(r.status_code, 413, r.text)
        self.assertEqual(r.status_code, 400, r.text)


if __name__ == "__main__":
    unittest.main()
