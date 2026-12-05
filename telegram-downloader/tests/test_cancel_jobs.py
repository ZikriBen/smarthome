"""0015: POST /jobs/cancel - only QUEUED jobs are cancelled; running/finished jobs are never touched; a cancelled
job is never claimed by a worker and survives the restart recovery untouched."""

import asyncio
import os
import tempfile
import unittest

import aiosqlite

from app.database import Database
from app.models import DownloadJob, JobStatus


def job(message_id):
    return DownloadJob(telegram_chat_id=777, telegram_chat_name="bot", telegram_message_id=message_id,
                       telegram_media_group_id=None, sender_id=None, sender_name=None, caption=None,
                       original_filename=f"f{message_id}.mkv", file_size=1)


class CancelJobsTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.dir.name, "jobs.sqlite3"))
        asyncio.run(self._seed())

    def tearDown(self):
        self.dir.cleanup()

    async def _seed(self):
        await self.db.initialize()
        for mid in (1, 2, 3, 4, 5):
            await self.db.create_job(job(mid))
        async with aiosqlite.connect(self.db.path) as db:
            for mid, status in ((2, "DOWNLOADING"), (3, "AVAILABLE"), (4, "RETRY_WAIT")):
                await db.execute("UPDATE download_jobs SET status=? WHERE telegram_message_id=?", (status, mid))
            await db.commit()

    async def _status(self, mid):
        async with aiosqlite.connect(self.db.path) as db:
            row = await (await db.execute("SELECT status FROM download_jobs WHERE telegram_message_id=?",
                                          (mid,))).fetchone()
            return row[0]

    def test_only_queued_jobs_are_cancelled(self):
        out = asyncio.run(self.db.cancel_queued(777, [1, 2, 3, 4, 99]))
        self.assertEqual(out[1], {"cancelled": True, "status": "CANCELLED"})
        self.assertEqual(out[2], {"cancelled": False, "status": "DOWNLOADING"})
        self.assertEqual(out[3], {"cancelled": False, "status": "AVAILABLE"})
        self.assertEqual(out[4], {"cancelled": False, "status": "RETRY_WAIT"})
        self.assertEqual(out[99], {"cancelled": False, "status": None})
        self.assertEqual(asyncio.run(self._status(2)), "DOWNLOADING")
        again = asyncio.run(self.db.cancel_queued(777, [1]))
        self.assertEqual(again[1], {"cancelled": False, "status": "CANCELLED"})     # idempotent

    def test_cancelled_job_is_never_claimed_and_survives_recovery(self):
        asyncio.run(self.db.cancel_queued(777, [1]))
        claimed = asyncio.run(self.db.claim_next_job())
        self.assertEqual(claimed.telegram_message_id, 5)                           # 1 skipped, 5 claimed
        asyncio.run(self.db.recover_incomplete_jobs())
        self.assertEqual(asyncio.run(self._status(1)), "CANCELLED")
        self.assertEqual(JobStatus(asyncio.run(self._status(1))), JobStatus.CANCELLED)



class CancelEndpointTests(CancelJobsTests):
    def _call(self, payload):
        from app.health import HealthServer

        class Req:
            async def json(self):
                if isinstance(payload, Exception):
                    raise payload
                return payload
        server = HealthServer(config=None, database=self.db, telegram=None)
        resp = asyncio.run(server.cancel_jobs(Req()))
        import json
        return resp.status, json.loads(resp.text)

    def test_endpoint(self):
        status, body = self._call({"chat_id": 777, "message_ids": [1, 2, True, -3, "x"]})
        self.assertEqual(status, 200)
        self.assertEqual(body["jobs"], {"1": {"cancelled": True, "status": "CANCELLED"},
                                        "2": {"cancelled": False, "status": "DOWNLOADING"}})
        self.assertEqual(self._call({"chat_id": "777", "message_ids": [1]})[0], 400)
        self.assertEqual(self._call({"chat_id": 777, "message_ids": "1"})[0], 400)
        self.assertEqual(self._call(ValueError("bad json"))[0], 400)


if __name__ == "__main__":
    unittest.main()
