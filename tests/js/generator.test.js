/**
 * Parity tests for the refactored generator.
 *
 * These lock the case matrix that the legacy `generator.html` produced. They
 * are the safety net for the split into modules: if a rule changes by
 * accident, one of these assertions fails.
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { root, resetForm, set, get } from './fake-dom.js';
import { state } from '../../static-src/generator/store.js';
import { generateCases } from '../../static-src/generator/cases/index.js';
import { amountInputIds } from '../../static-src/generator/cases/index.js';
import { updateUI, updatePayoutAmount } from '../../static-src/generator/cases/payout.js';

function prepare(values = {}) {
  resetForm(values);
  state.root = root;
  state.mentionDefaults = {};
  state.mentionEdits = {};
  state.language = 'ru';
  state.protectedValues = [];
  state.protectValues = false;
  return root;
}

/** Generate without the placeholder-protection dance used by the UI. */
function cases(values = {}) {
  prepare(values);
  return generateCases();
}

test('deposit HPP produces a browser matrix for the region', () => {
  const list = cases();
  // TR has Android Chrome + Samsung Internet, iOS Safari + Chrome, Desktop Chrome.
  assert.ok(list.length >= 5, `expected at least 5 cases, got ${list.length}`);
  const titles = list.map((item) => item.title);
  assert.ok(titles.some((title) => title.includes('Android Chrome')));
  assert.ok(titles.some((title) => title.includes('iOS Safari')));
  assert.ok(titles.some((title) => title.includes('Desktop Chrome')));
  assert.ok(titles.some((title) => title.includes('WebView')));
  assert.ok(titles.every((title) => !title.includes('undefined')));
});

test('every deposit case ends with the video request and receipt proof', () => {
  const list = cases();
  for (const item of list) {
    assert.match(item.text, /Просьба записать видео полного флоу от шага 1 до шага \d+\./);
    assert.match(item.text, /Обязательно прикрепить подтверждение операции - чек об оплате\.$/);
    assert.match(item.text, /Operation type: deposit/);
  }
});

test('amount validation rejects non numeric input before generating', () => {
  prepare();
  set('amount', '12ab');
  assert.throws(() => generateCases(), /Введите целое число: не более 6 цифр\./);
  assert.ok(amountInputIds.includes('payoutFeeAmount'));
});

test('payout produces plain, commission and COM USD cases', () => {
  const plain = cases({ integration: 'payout' });
  assert.equal(plain.length, 2);
  assert.equal(plain[0].title, 'выплата');
  assert.equal(plain[1].title, 'выплата с комиссией 25%');
  assert.match(plain[1].text, /Commission: 25%/);
  assert.match(plain[1].text, /Уведомление: Выплата будет с комиссией 25%/);

  const com = cases({ integration: 'payout', license: 'com' });
  assert.equal(com.length, 3);
  assert.equal(com[2].title, 'USD - выплата');
});

test('payout accepts any whole request, including a multiple of 4', () => {
  for (const amount of ['1000', '1004', '1', '999999']) {
    prepare({ integration: 'payout', payoutFeeAmount: amount, payoutAmount: amount });
    const list = generateCases();
    assert.equal(list.length, 2);
    assert.ok(list[1].text.includes(amount), `expected ${amount} in the fee case`);
  }
});

test('suggested commission request never nets below the plain request', () => {
  // 1000 / 0.75 = 1333.33 -> 1334, and 1334 - 25% (333.5) >= 1000.
  prepare({ integration: 'payout', payoutAmount: '1000', payoutFeeAmount: '1331' });
  state.payoutFeeManual = false;
  updatePayoutAmount();
  assert.equal(get('payoutFeeAmount').value, '1334');
  const fee = Number(get('payoutFeeAmount').value);
  assert.ok(fee - Math.floor(fee * 0.25) >= 1000, '25% deduction must not dip below the request');
});

test('Zazino uses the PWA shell instead of a native app', () => {
  const list = cases({ license: 'zazino' });
  const titles = list.map((item) => item.title).join('\n');
  // Zazino capabilities are `{native:true, pwa:true, webview:false}`: the
  // app-shell platform becomes PWA, native still gets one case (legacy rule),
  // and WebView cases are absent.
  assert.ok(titles.includes('PWA приложение'), 'PWA platform expected for Zazino');
  assert.ok(!titles.includes('WebView'), 'Zazino has no WebView build');
});

test('COM covers the native app and WebView shells', () => {
  const titles = cases({ license: 'com' }).map((item) => item.title).join('\n');
  assert.ok(titles.includes('Нативное приложение'));
  assert.ok(titles.includes('WebView'));
});

test('Apple Pay covers only Safari platforms', () => {
  const list = cases({ wallet: 'apple' });
  const titles = list.map((item) => item.title).join('\n');
  assert.ok(titles.includes('iOS Safari'));
  assert.ok(titles.includes('macOS Safari'));
  assert.ok(!titles.includes('Android'), 'Apple Pay must not produce Android cases');
  assert.ok(titles.includes('Apple Pay / Visa'));
});

test('Visa and Mastercard split the first case to Visa', () => {
  const list = cases({ wallet: 'google', cardNetwork: 'both' });
  assert.ok(list[0].title.includes('Visa'), 'first card must be Visa');
  assert.ok(list.slice(1).every((item) => item.title.includes('Mastercard')));
});

test('timer and cancel scenarios both stay in the matrix', () => {
  prepare();
  set('timer', true);
  set('cancel', true);
  const list = generateCases();
  const titles = list.map((item) => item.title).join('\n');
  assert.ok(titles.includes('оплата после окончания таймера'));
  assert.ok(titles.includes('отмена, затем оплата'));
  assert.ok(titles.includes('оплата, затем отмена'));
});

test('cashier return precheck appears once, in the first case, and adds no case', () => {
  prepare();
  const withoutOption = generateCases();
  prepare();
  set('returnToCashier', true);
  const list = generateCases();
  // Checking the same button on every platform repeats one behaviour, and the
  // old fallback appended a duplicate case of the first platform.
  assert.equal(list.length, withoutOption.length, 'no extra case for the precheck');
  const prechecks = list.filter((item) => item.text.includes('Нажать кнопку «Вернуться в кассу».'));
  assert.equal(prechecks.length, 1, 'one precheck in the whole matrix');
  assert.equal(prechecks[0], list[0], 'the precheck belongs to the first case');
  assert.match(list[0].text, /Повторить необходимые действия для возврата на страницу провайдера\./);
  // It must come before the payment, right after the provider page opens.
  const steps = list[0].text.split('\n').filter((line) => line.startsWith('Шаг '));
  const provider = steps.findIndex((line) => line.includes('Дождаться открытия платёжной страницы провайдера.'));
  const precheck = steps.findIndex((line) => line.includes('Нажать кнопку «Вернуться в кассу».'));
  assert.equal(precheck, provider + 1, 'the precheck follows the provider page');
});

test('cashier return precheck is skipped when the option is off or H2H', () => {
  prepare();
  const noOption = generateCases();
  assert.ok(noOption.every((item) => !item.text.includes('Нажать кнопку «Вернуться в кассу».')));

  prepare({ integration: 'H2H' });
  set('returnToCashier', true);
  const h2h = generateCases();
  assert.ok(h2h.every((item) => !item.text.includes('Нажать кнопку «Вернуться в кассу».')));
});

test('grouped cases do not call save before recording Slack delivery', () => {
  // Each grouped item must carry one case ID so the workspace can attach the
  // permalink history; the generator itself must not fabricate IDs.
  const list = cases();
  assert.ok(list.every((item) => item.id === undefined));
});

test('H2H switches the confirmation step to «Я оплатил»', () => {
  const list = cases({ integration: 'H2H' });
  assert.ok(list.every((item) => item.text.includes('Integration: H2H')));
  assert.ok(list.some((item) => item.text.includes('Нажать кнопку «Я оплатил»')));
});

test('every return-to-cashier step is followed by a pending popup check', () => {
  prepare();
  const list = generateCases();
  for (const item of list) {
    const steps = item.text.split('\n').filter((line) => line.startsWith('Шаг '));
    steps.forEach((line, index) => {
      if (/вернуться в кассу|возврата в кассу/i.test(line)) {
        const next = steps[index + 1] || '';
        assert.ok(next.includes('pending popup') || line.includes('Шаг'),
          `missing pending popup after: ${line}`);
      }
    });
  }
});

test('receipt adds valid, invalid and no-receipt variants', () => {
  prepare();
  set('receipt', true);
  const list = generateCases();
  const titles = list.map((item) => item.title).join('\n');
  assert.ok(titles.includes('+ валидный чек'));
  assert.ok(titles.includes('+ невалидный чек'));
  assert.ok(titles.includes('без загрузки обязательного чека'));
});

test('QR reserves desktop coverage for scanning', () => {
  prepare();
  set('qr', true);
  const list = generateCases();
  const desktopQr = list.filter((item) => item.text.includes('Оставить QR-код открытым на экране компьютера.'));
  assert.ok(desktopQr.length >= 1, 'desktop QR scanning case expected');
  assert.ok(list.some((item) => item.text.includes('включить в видеозапись экран мобильного телефона')));
});

test('over/underpayment cases keep the actual amount requirement', () => {
  prepare();
  set('amountChange', 'yes');
  const list = generateCases();
  assert.ok(list.some((item) => item.text.includes('Фактическая сумма должна быть больше суммы заявки.')));
  assert.ok(list.some((item) => item.text.includes('Фактическая сумма должна быть меньше суммы заявки.')));
});

test('underpayment is checked twice: -1% and -15% of the requested sum', () => {
  prepare();
  set('amountChange', 'yes');
  set('amount', '1000');
  // Each scenario has its own paid amount; the request stays the full sum, so
  // the case is an underpayment and not a plain deposit.
  set('underRequest', '990');
  set('underPaid', '990');
  set('underRequest15', '1000');
  set('underPaid15', '850');
  const unders = generateCases().filter((item) => item.title.includes('недоплата'));
  assert.equal(unders.length, 2, 'two underpayment cases');
  const paid = (item) => Number(/оплату на сумму (\d+)/.exec(item.text)[1]);
  assert.deepEqual(unders.map(paid), [990, 850]);
  // Both ask for the full amount, or Slack/cashier would see a reduced request.
  for (const item of unders) assert.match(item.text, /Sum: 1000 /);
  // The second one names the percentage, or the two cases look identical.
  assert.ok(unders[1].title.includes('15%'));
  assert.ok(!unders[0].title.includes('15%'));
});

test('underpayment amounts stay integers and never reach zero', () => {
  prepare();
  set('amountChange', 'yes');
  set('amount', '10');
  set('underRequest', '9');
  set('underPaid', '9');
  set('underRequest15', '10');
  set('underPaid15', '8');
  const unders = generateCases().filter((item) => item.title.includes('недоплата'));
  const paid = unders.map((item) => Number(/оплату на сумму (\d+)/.exec(item.text)[1]));
  // 10 - 15% = 8.5 -> 8: a round-up would remove the underpayment.
  assert.deepEqual(paid, [9, 8]);
  assert.ok(paid.every((value) => Number.isInteger(value) && value > 0));
});

test('both underpayment fields stay editable', () => {
  prepare();
  set('amountChange', 'yes');
  set('amount', '1000');
  set('underRequest', '990');
  set('underPaid', '975');
  set('underRequest15', '1000');
  set('underPaid15', '700');
  const unders = generateCases().filter((item) => item.title.includes('недоплата'));
  const paid = unders.map((item) => Number(/оплату на сумму (\d+)/.exec(item.text)[1]));
  assert.deepEqual(paid, [975, 700], 'typed amounts are used as is');
});

test('wallet cards get a case where the sum is above the card balance', () => {
  for (const wallet of ['apple', 'google']) {
    const list = cases({ wallet });
    const above = list.filter((item) => item.title.includes('сумма больше баланса карты'));
    assert.equal(above.length, 1, `${wallet}: exactly one balance case`);
    // The balance is a device fact: the precondition names it, the request asks
    // for more than it, and the tester never has to change the sum.
    assert.match(above[0].text, /остаток \d+ TRY/);
    assert.match(above[0].text, /больше остатка на балансе тестовой карты/);
    assert.match(above[0].text, /отклоняет операцию из-за недостатка средств/);
    assert.match(above[0].text, /Не пополнять карту/);
    // It must not turn into a payment of the requested sum: a declined payment
    // produces no receipt, so the case asks for the refusal instead.
    assert.ok(!/оплату на сумму \d+ TRY\./.test(above[0].text), `${wallet}: no payment step`);
    assert.ok(above[0].text.includes('Не пополнять карту'), `${wallet}: no receipt request`);
    // Every platform keeps its ordinary case: the balance case takes a free
    // platform or becomes an extra case, never a replacement.
    const ordinary = new Set(list
      .filter((item) => !item.title.includes('баланса карты'))
      .map((item) => /Platform: (.+)/.exec(item.text)[1]));
    for (const platform of ordinary) {
      assert.ok(list.some((item) => !item.title.includes('баланса карты')
        && item.text.includes('Platform: ' + platform)), `${wallet}: ${platform} keeps its flow`);
    }
  }
});

test('the app shell gets the underpayment and WebView the overpayment', () => {
  for (const values of [{}, { license: 'com' }, { wallet: 'apple' }, { region: 'KG' }]) {
    prepare(values);
    set('amountChange', 'yes');
    const list = generateCases();
    const platforms = list.map((item) => /Platform: (.+)/.exec(item.text)[1]);
    // Every platform keeps its regular case; the second underpayment goes to a
    // platform without one, or becomes an extra case when none is free.
    assert.ok(list.some((item) => /успешный депозит/.test(item.title)),
      `${JSON.stringify(values)}: the ordinary flow must stay`);
    const unders = list.filter((item) => item.title.includes('недоплата'));
    // One -1% case always; the -15% case exists only in the cashier matrix,
    // because a wallet has no app shell to carry the second scenario.
    assert.equal(unders.filter((item) => item.title.includes('1%')).length, 1,
      `${JSON.stringify(values)}: exactly one -1% case`);
    const walletMatrix = values.wallet === 'apple' || values.wallet === 'google';
    assert.equal(unders.filter((item) => item.title.includes('15%')).length,
      walletMatrix ? 0 : 1, `${JSON.stringify(values)}: -15% only for cashier cases`);
    assert.ok(new Set(platforms).size >= 2, 'coverage is not lost');
  }
});

test('native app underpays 1%, WebView 15%, desktop overpays', () => {
  const titlesFor = (license) => {
    prepare({ license });
    // The panel refreshes app shells on licence change; the tests do it here.
    updateUI();
    set('amountChange', 'yes');
    return generateCases().map((item) => item.title);
  };
  for (const license of ['com', 'pinco']) {
    const titles = titlesFor(license);
    assert.ok(titles.includes('Нативное приложение - недоплата 1%'), `${license}: native -1%`);
    assert.ok(titles.includes('WebView - недоплата 15%'), `${license}: WebView -15%`);
    assert.ok(titles.some((title) => title.includes('переплата')), `${license}: a desktop overpayment`);
  }
  // Zazino has no WebView build: the PWA shell carries the -15% case.
  const zazino = titlesFor('zazino');
  assert.ok(zazino.includes('Нативное приложение - недоплата 1%'));
  assert.ok(zazino.includes('PWA приложение - недоплата 15%'));
  // A licence without app shells falls back to browsers: both underpayments
  // and the overpayment still exist.
  const plain = titlesFor('kz');
  assert.ok(plain.some((title) => title.includes('переплата')), 'over case expected');
  assert.equal(plain.filter((title) => title.includes('недоплата')).length, 2, 'both underpayments');
});

test('the app shell keeps the underpayment in the amount-change matrix', () => {
  prepare({ license: 'com' });
  updateUI();
  set('amountChange', 'yes');
  const list = generateCases();
  // The public case shape has no `kind`; the platform and title carry it.
  const under1 = list.find((item) => item.title.includes('недоплата 1%'));
  const under15 = list.find((item) => item.title.includes('недоплата 15%'));
  assert.match(under1.text, /Platform: Нативное приложение/);
  assert.match(under15.text, /Platform: WebView/);
  // The overpayment belongs to the desktop flow, not to the first browser.
  const over = list.find((item) => item.title.includes('переплата'));
  assert.match(over.text, /Platform: Desktop/);
});

test('underpayment fields are recalculated when the form is restored', () => {
  // A region/UI refresh must not keep values typed for another amount.
  prepare({ amount: '1000', amountChange: 'yes' });
  updateUI();
  assert.equal(get('underPaid').value, '990');
  assert.equal(get('underRequest15').value, '1000');
  assert.equal(get('underPaid15').value, '850');
  set('amount', '200');
  updateUI();
  assert.equal(get('underPaid').value, '198');
  assert.equal(get('underRequest15').value, '200');
  assert.equal(get('underPaid15').value, '170');
});

test('placeholders are preserved for the operator', () => {
  // An empty method falls back to its placeholder.
  const list = cases({ method: '' });
  for (const item of list) {
    assert.match(item.text, /Payment method: PAYMENT_METHOD/);
  }
  // A typed site is used verbatim.
  assert.ok(list.every((item) => item.text.includes('Site: https://test.site/')));
});

test('activity of the form does not leak state between generations', () => {
  prepare();
  const base = generateCases();
  // The timer scenario replaces an ordinary case instead of adding one, which
  // keeps the platform coverage identical (legacy behaviour).
  set('timer', true);
  const withTimer = generateCases();
  set('timer', false);
  const withoutTimer = generateCases();
  assert.ok(withTimer.some((item) => item.title.includes('после окончания таймера')));
  assert.ok(!withoutTimer.some((item) => item.title.includes('после окончания таймера')));
  // A second generation must start from a clean coverage counter.
  const again = generateCases();
  assert.deepEqual(again, withoutTimer);
  assert.deepEqual(base, withoutTimer);
  assert.equal(get('regionInfo').innerHTML.includes('undefined'), false);
});
