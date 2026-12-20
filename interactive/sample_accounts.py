"""A small stand-in for the bank's account page, with invented accounts.

The bank's account picker selects on mousedown. A click handler here hid a real bug.
"""
_HTML = """
<ul><li class="savings" onclick="document.querySelector('section').hidden=false">Sample</li></ul>
<section hidden>
  <div name="account">
    <button class="drop-down-label" onclick="document.querySelector('ul.drop-down-list').hidden=false">1111111111</button>
    <ul class="drop-down-list" hidden>
      <li onmousedown="choose()"><span class="ng-binding">2222222222</span></li>
      <li><span class="ng-binding">1111******0000</span></li>
      <li><span class="ng-binding">1111111111</span></li>
    </ul>
  </div>
  <ul>
    <li><span>Available Balance</span><strong id="available">LKR 5,000.00</strong></li>
    <li><span>Current Balance</span><strong id="current">LKR 5,100.00</strong></li>
    <li><span>Total Holds</span><strong id="holds">LKR 100.00</strong></li>
  </ul>
  <table><tbody>
    <tr ng-repeat="transaction in transactions">
      <td><span class="arrow icon">Debit</span></td><td>18/12/2026</td>
      <td><div class="no-border" id="description">Sample purchase</div></td>
      <td class="amount" id="amount">100.00</td><td class="amount ng-scope" id="balance">5,100.00</td>
    </tr>
  </tbody></table>
</section>
<script>
function choose() {
  document.querySelector('ul.drop-down-list').hidden=true;
  document.querySelector('.drop-down-label').textContent='2222222222';
  document.querySelector('#available').textContent='USD 120.00';
  document.querySelector('#current').textContent='USD 120.00';
  document.querySelector('#holds').textContent='USD 0.00';
  setTimeout(() => {
    document.querySelector('.arrow').textContent='Credit';
    document.querySelector('#description').textContent='Sample deposit';
    document.querySelector('#amount').textContent='20.00';
    document.querySelector('#balance').textContent='120.00';
  }, 525);
}
</script>
"""
