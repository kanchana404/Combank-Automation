"""No browser, disk statement files or network needed."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
import json
import socket
import threading
import unittest

import browser_api
import native


def read_reply(obj, read=True):
    with TemporaryDirectory() as temp, patch.object(browser_api, 'RUNTIME', Path(temp)):
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(Path(temp) / 'statement.sock'))
            server.listen()
            def send():
                with server.accept()[0] as conn:
                    assert conn.recv(1) == (b'R' if read else b'S')
                    conn.sendall(json.dumps(obj).encode())
            thread = threading.Thread(target=send, daemon=True)
            thread.start()
            try:
                return browser_api.browser_result(read)
            finally:
                thread.join(2)


def sample_panels():
    return [{"currency": unit, "account_number": "123456780" + str(i),
             "current_balance": unit + " 1,000.00", "available_balance": unit + " 975.50",
             "total_holds": unit + " 24.50", "transaction_count": 2,
             "transactions":[{"date":"01/02/2026", "description":"Purchase", "amount":"5.25",
                              "type":"debit","available_balance":"1,000.00","extra_details":"Shop"},
                             {"date":"30/01/2026", "description":"Deposit", "amount":"100.00",
                              "type":"credit","available_balance":"1,005.25"}]}
            for i,unit in enumerate(["LKR","USD"])]


class LiveTests(unittest.TestCase):
    def test_local_account_pair(self):
        rows = sample_panels()
        pair = {a["currency"]: a["account_number"] for a in rows}
        reply = {"success": True, "accounts": rows}
        with TemporaryDirectory() as temp, patch.dict(native.os.environ, {"COMBANK_ACCOUNTS_FILE": temp + "/pair"}), \
                patch.object(native, "request", return_value=reply) as send:
            path = Path(temp) / "pair"
            for invalid in (None, {}, {"LKR": "11111111", "USD": "11111111"}):
                if invalid is not None:
                    path.write_text(json.dumps(invalid))
                self.assertEqual(native.read_accounts()["detail"], "account_list:configuration")
            send.assert_not_called()
            path.write_text(json.dumps(pair))
            self.assertEqual(native.read_accounts(), reply)
            send.assert_called_once_with("read", accounts=pair)
            rows[0]["account_number"] = "99999999"
            self.assertEqual(native.read_accounts()["detail"], "account_picker:unexpected_pair")

    def test_one_call(self):
        desktop = Mock()
        desktop.remaining.side_effect = [0, 800, 799]
        desktop.start.return_value = (201, {"view_code": "private"})
        with patch.object(browser_api, "browser_result", side_effect=[
                (200, {"state":"loading"}), (200, {"state":"login_required"})]), \
                patch.object(browser_api.time, "sleep"):
            self.assertEqual(browser_api.sync(desktop), (409, {"success":False, "error":"login_required"}))
        desktop.start.assert_called_once()
        desktop.stop.assert_called_once()

    def test_challenge_never_triggers_a_read(self):
        for reason in ("verification_required", "bank_attention_required", "login_required"):
            desktop = Mock()
            desktop.remaining.return_value = 800
            with patch.object(browser_api, "browser_result", return_value=(200,{"state":reason})) as host:
                self.assertEqual(browser_api.sync(desktop), (409, {"success":False,"error":reason}))
            host.assert_called_once_with(False)
            desktop.stop.assert_not_called()

    def test_closed_mid_read(self):
        desktop = Mock()
        desktop.remaining.side_effect = [800, 799, 0]
        with patch.object(browser_api, "browser_result", side_effect=[
                (200, {"state":"ready"}), (200, {"success":True, "accounts":["private"]})]):
            self.assertEqual(browser_api.sync(desktop), (409, {"success":False,"error":"browser_closed"}))

    def test_active_session_is_preserved(self):
        desktop = Mock()
        desktop.remaining.return_value = 800
        data = (200, {"success":True, "source":"combank_digital"})
        with patch.object(browser_api, "browser_result", side_effect=[(200, {"state":"ready"}), data]):
            self.assertEqual(browser_api.sync(desktop), data)
        desktop.start.assert_not_called()
        desktop.stop.assert_not_called()

    def test_signed_out(self):
        for code in ['login_required', 'verification_required', 'bank_attention_required']:
            self.assertEqual(read_reply({'success':False,'error':code}), (409,{'success':False,'error':code}))

    def test_state(self):
        status, result = read_reply({'success':True, 'state':'ready'}, False)
        self.assertEqual((status,result), (200, {'extension':'connected','state':'ready'}))

    def test_require_two(self):
        rows = sample_panels()
        result = {"accounts":rows, "account_count":2, "success":True}
        status, data = read_reply(result)
        self.assertEqual(status, 200)
        self.assertEqual(data["source"],"combank_digital")
        self.assertEqual(data["transaction_count"],4)
        for expected, actual in zip(rows, data["accounts"]):
            self.assertEqual(actual["balance"],expected["available_balance"])
            self.assertEqual(actual["current_balance"],expected["current_balance"])
            self.assertEqual(actual["total_holds"],expected["total_holds"])
            self.assertEqual(actual["latest_transaction_date"],"2026-02-01")
            self.assertEqual(actual["oldest_transaction_date"],"2026-01-30")
            self.assertEqual(actual["transactions"][0]["balance_after"],"1,000.00")
            self.assertEqual(actual["transactions"][0]["extra_details"],"Shop")
            self.assertEqual(actual["transactions"][1]["currency"],actual["currency"])
        rows[1]["currency"]="LKR"
        self.assertEqual(read_reply(result)[0],502)
        rows.pop()
        self.assertEqual(read_reply(result)[0],502)

    def test_invalid_panels_do_not_return_partial_financial_data(self):
        for field, value in (("date","32/01/2026"), ("available_balance",""),
                            ("type","unknown"), ("amount","USD 5.00"),
                            ("extra_details",{"untrusted":"field"})):
            panels = sample_panels()
            panels[0]["transactions"][0][field]=value
            status, data = read_reply({"success":True,"account_count":2,"accounts":panels})
            self.assertEqual(status,502)
            self.assertEqual(data, {"success":False,"error":"incomplete_statement"})

    def test_preserve_same_amount_same_day_payments_with_distinct_balances(self):
        panels = sample_panels()
        entries = panels[0]["transactions"]
        entries[1] = dict(entries[0], available_balance="1,005.25")
        panels[0]["internal_note"] = "PRIVATE"
        entries[0]["misc"] = "PRIVATE"
        res = browser_api.statement_response({"accounts":panels,"account_count":2,"success":True})
        self.assertEqual([t["balance_after"] for t in res["accounts"][0]["transactions"]], ["1,000.00","1,005.25"])
        self.assertNotIn("PRIVATE",json.dumps(res))

    def test_row_without_a_balance_is_kept_apart_and_empty_accounts_are_allowed(self):
        panels = sample_panels()
        panels[0]["transactions"][0]["available_balance"] = "-"
        panels[0]["total_holds"] = "Not found"
        panels[1].update(transactions=[], transaction_count=0)
        status, data = read_reply({"success":True,"account_count":2,"accounts":panels})
        first, second = data["accounts"]
        self.assertEqual((status, data["transaction_count"], first["total_holds"]), (200, 1, "Not found"))
        self.assertEqual([t["description"] for t in first["transactions"]], ["Deposit"])
        self.assertEqual([t["description"] for t in first["pending_transactions"]], ["Purchase"])
        self.assertNotIn("balance_after", first["pending_transactions"][0])
        self.assertEqual((second["transactions"], second["latest_transaction_date"]), ([], None))

    def test_failure_detail_is_fixed_words_only(self):
        failed = {"success":False, "error":"accounts_unavailable"}
        detail = "second_account:currency"
        self.assertEqual(read_reply({**failed, "detail":detail}), (409, {**failed, "detail":detail}))
        for other in ("Balance 5,000.00", "a:b:c", "first_account:12345678", 5):
            self.assertEqual(read_reply({**failed, "detail":other}), (409, failed))

    def test_hide_diagnostics(self):
        self.assertEqual(read_reply({'error':'sensitive', 'success':False}),
                         (409, {'success':False, 'error':'page_unavailable'}))


if __name__ == '__main__':
    unittest.main()
