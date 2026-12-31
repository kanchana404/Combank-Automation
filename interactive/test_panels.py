"""Offline fixture only. Needs Playwright and Google Chrome."""
from pathlib import Path

from playwright.sync_api import sync_playwright
from sample_accounts import _HTML


def run(page):
    base = 'https://www.combankdigital.com/'
    script = (Path(__file__).parent / 'extension' / 'panels.js').read_text()

    def load(html=_HTML, url=base):
        # Only the synthetic document is fulfilled. No network access.
        def offline(route):
            if route.request.is_navigation_request() and route.request.resource_type == 'document':
                route.fulfill(status=200, content_type='text/html', body=html)
            else:
                route.abort()

        page.unroute('**/*')
        page.route('**/*', offline)
        page.goto(url)
        page.evaluate(script)
        page.evaluate(script)  # isolated-world injection must be repeatable

    def read():
        result = page.evaluate('bankPanels.read()')
        details.append(result.pop('detail', None))
        return result

    details = []

    load()
    assert page.evaluate('bankPanels.state()') == 'ready'
    assert page.locator('section').is_hidden()
    result, concurrent = page.evaluate('Promise.all([bankPanels.read(), bankPanels.read()])')
    assert concurrent == {'success': False, 'error': 'busy'}
    assert result['success'] is True and result['account_count'] == 2
    first, second = result['accounts']
    assert (first['currency'], second['currency']) == ('LKR', 'USD')
    assert first['account_number'] == '1111111111'
    assert second['account_number'] == '2222222222'
    assert first['transaction_count'] == second['transaction_count'] == 1
    assert first['transactions'][0]['type'] == 'debit'
    assert second['transactions'][0]['type'] == 'credit'
    assert second['transactions'][0]['available_balance'] == '120.00'

    for markup, expected in [
        ('<input type="password">', 'login_required'),
        ('<input autocomplete="one-time-code">', 'verification_required'),
        ('<div role="dialog">Alert</div>', 'bank_attention_required'),
        ('<dialog open>Confirm</dialog>', 'bank_attention_required'),
    ]:
        load(markup + _HTML)
        assert page.evaluate('bankPanels.state()') == expected
        assert read() == {'success': False, 'error': expected}
        assert page.locator('section').is_hidden()

    for wrapper in ('<form><button>', '<a href="/payment">', '<div contenteditable="true">'):
        load(wrapper + _HTML)
        assert read() == {'success': False, 'error':'accounts_unavailable'}
        assert page.locator('section').is_hidden()

    load(url='https://not-the-bank.invalid/')
    assert read() == {'success': False, 'error': 'bank_attention_required'}
    assert page.locator('section').is_hidden()
    load(_HTML.replace('2222222222', '1111111111'))
    assert read() == {'success': False, 'error': 'accounts_unavailable'}
    assert details[-1] == 'account_picker:ambiguous'

    pair = {"LKR": "1111111111", "USD": "2222222222"}
    extra = '<li><span class="ng-binding">3333333333</span></li>'
    expanded = _HTML.replace('<li onmousedown', extra + '<li onmousedown')
    load(expanded)
    assert read()["success"] is False and details[-1] == "account_picker:ambiguous"
    for markup in (expanded, expanded.replace('>1111111111</span>', '>masked</span>'),
                   expanded.replace('>2222222222</span>', '>2222222222</span><span class="ng-binding">2222222222</span>')):
        load(markup)
        pinned = page.evaluate('pair => bankPanels.read(pair)', pair)
        assert pinned['success'] and {a['currency']:a['account_number'] for a in pinned['accounts']} == pair

    for markup, expected in [
        (expanded.replace('2222222222', '4444444444'), 'account_picker:target_missing'),
        (expanded.replace('3333333333', '2222222222'), 'account_picker:duplicate_target'),
        (expanded.replace('1111111111', '3333333333'), 'first_account:unexpected_pair'),
    ]:
        load(markup)
        page.evaluate('() => {let t = 0; performance.now = () => (t += 5000)}')
        stopped = page.evaluate('pair => bankPanels.read(pair)', pair)
        assert stopped == {'success': False, 'error': 'accounts_unavailable', 'detail': expected}, stopped
    load(expanded)
    assert page.evaluate('bankPanels.read({})').get('detail') == 'account_list:configuration'

    # The bank covers the page with "Please wait" while each account loads. Treating that
    # as a warning stopped every real read. A titled one asks for approval and must stop.
    wait = '<div class="modal-overlay" style="position:fixed;inset:0">Please wait</div>'
    load(_HTML.replace("function choose() {", "function choose() { document.body.insertAdjacentHTML("
                       f"'beforeend', '{wait}');")
         .replace("setTimeout(() => {", "setTimeout(() => { document.querySelector('.modal-overlay').remove();"))
    assert read()['success'] is True
    load(wait + _HTML)
    assert page.evaluate('bankPanels.state()') == 'loading'
    load(wait.replace('modal-overlay', 'modal-overlay spinner-modal') + _HTML)
    assert read() == {'success': False, 'error': 'verification_required'}

    # Ordinary accounts: nothing on hold, no postings yet, a pending row, folded remarks.
    load(_HTML.replace('<li><span>Total Holds</span><strong id="holds">LKR 100.00</strong></li>', '')
         .replace("document.querySelector('#holds').textContent='USD 0.00';", ''))
    assert [a['total_holds'] for a in read()['accounts']] == ['Not found', 'Not found']
    load(_HTML.replace('<table>', '<table class="transactions">').replace("setTimeout(() => {", """setTimeout(() => {
        document.querySelector('tbody').innerHTML =
          '<tr><td class="beneficiary">No transactions were found.</td></tr>'; return;"""))
    assert [a['transaction_count'] for a in read()['accounts']] == [1, 0]
    load(_HTML.replace('id="balance">5,100.00', 'id="balance">-').replace(
        'Sample purchase</div>', 'Sample purchase<div class="extra no-border" hidden>To  <b>Shop</b></div></div>'))
    row = read()['accounts'][0]['transactions'][0]
    assert (row['available_balance'], row['extra_details'], row['description']) == ('-', 'To Shop', 'Sample purchase')

    # Accelerate only the failure timeout in the synthetic document.
    for malformed, detail in (
        (_HTML.replace('}, 525);', '}, 60000);'), 'second_account:previous_account'),
        (_HTML.replace('18/12/2026', '31/02/2026'), 'first_account:row'),
        (_HTML.replace('5,100.00', '5,10.00'), 'first_account:currency'),
        (_HTML.replace('USD 120.00', 'LKR 120.00'), 'second_account:currency'),
        (_HTML.replace('USD 0.00', ''), 'second_account:holds'),
        (_HTML.replace('tr ng-repeat="transaction in transactions"', 'tr'), 'first_account:no_rows'),
    ):
        load(malformed)
        page.evaluate("""() => {
            let clock = 0;
            performance.now = () => (clock += 3500);
        }""")
        assert read() == {'success': False, 'error': 'accounts_unavailable'}
        assert details[-1] == detail, details[-1]

    load(_HTML.replace("function choose() {", """function choose() {
        document.body.insertAdjacentHTML('afterbegin', '<div role="dialog">Verification</div>');
    """))
    assert read() == {'success': False, 'error': 'bank_attention_required'}


if __name__ == '__main__':
    with sync_playwright() as p:
        browser = p.chromium.launch(channel='chrome', headless=True)
        try:
            run(browser.new_page(service_workers='block', offline=True))
        finally:
            browser.close()
    print("Offline panel tests passed")
