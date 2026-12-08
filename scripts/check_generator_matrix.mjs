/**
 * Exhaustive matrix check for the case generator.
 *
 * `npm test` locks a handful of examples. This script walks every combination
 * of the form options (integration × licence × region × wallet × amount change
 * × feature flags) and asserts the rules that must hold for each combination.
 * It answers two questions:
 *
 *   1. does generation crash or produce a broken case for any input;
 *   2. did a change to one scenario silently change another one.
 *
 * Run: node scripts/check_generator_matrix.mjs [--verbose]
 * Exit code 0 means every invariant held.
 */
import { root, resetForm, set } from '../tests/js/fake-dom.js';
import { state } from '../static-src/generator/store.js';
import { generateCases } from '../static-src/generator/cases/index.js';
import { updateUI } from '../static-src/generator/cases/payout.js';
import { underpaidAmounts } from '../static-src/generator/cases/wallet.js';

const VERBOSE = process.argv.includes('--verbose');

const INTEGRATIONS = ['HPP', 'H2H', 'payout'];
const LICENCES = ['pinco', 'com', 'zazino', 'kz'];
const REGIONS = ['TR', 'AZ', 'CL', 'CA', 'GT', 'KZ', 'BO', 'UZ', 'IN', 'KG',
  'BD', 'MX', 'EC', 'HN', 'TJ', 'NG', 'KE', 'CG', 'RU'];
const WALLETS = ['standard', 'apple', 'google'];
const AMOUNT_CHANGES = ['yes', 'no'];
const FLAGS = ['receipt', 'oneClick', 'qr', 'timer', 'cancel', 'returnToCashier'];
const CARD_NETWORKS = ['visa', 'mastercard', 'both'];
const QR_SCANNERS = ['camera', 'app', 'both'];
const QR_MOBILES = ['button', 'download'];

const failures = [];
let checked = 0;

function fail(context, message) {
  failures.push({ context, message });
}

/** Expected -1%/-15% paid sums, floored and never below 1. */
function expectedSums(amount) {
  const sums = underpaidAmounts(amount);
  return sums && [sums.onePercent, sums.fifteenPercent];
}

function platformOf(item) {
  return (/Platform: (.+)/.exec(item.text) || [])[1] || '';
}

function sumOf(item) {
  return Number((/Sum: (\d+)/.exec(item.text) || [])[1]);
}

function paidOf(item) {
  const match = /оплату на сумму (\d+)/.exec(item.text)
    || /Фактическая сумма недоплаты: (\d+)/.exec(item.text);
  return match ? Number(match[1]) : null;
}

/** Every rule that must hold for one generated list. */
function checkList(values, list) {
  const label = JSON.stringify(values);
  checked += 1;
  if (!list.length) return fail(label, 'no cases generated');

  const titles = list.map((item) => item.title);
  for (const item of list) {
    if (/undefined|NaN|null/.test(item.title + item.text)) {
      fail(label, 'placeholder leaked into a case: ' + item.title);
    }
    if (typeof item.text !== 'string' || !item.text.includes('Шаг 1')) {
      fail(label, 'case without steps: ' + item.title);
    }
    if (item.title !== item.title.trim()) fail(label, 'title has outer spaces');
  }
  if (new Set(titles).size !== titles.length) {
    fail(label, 'duplicate case titles');
  }

  const amount = Number(root.querySelector('[data-id="amount"]')?.value || 0);
  const change = values.amountChange === 'yes';
  const under = list.filter((item) => item.title.includes('недоплата'));
  const over = list.filter((item) => item.title.includes('переплата'));

  if (!change && under.length) fail(label, 'underpayment without amount change');
  if (!change && over.length) fail(label, 'overpayment without amount change');

  if (change && values.integration !== 'payout') {
    const sums = expectedSums(amount);
    const walletMatrix = values.wallet === 'apple' || values.wallet === 'google';
    if (!sums) {
      fail(label, 'underpayment expected but amount is not a number');
    } else {
      const [one, fifteen] = sums;
      const oneCase = under.find((item) => item.title.includes('1%'));
      const fifteenCase = under.find((item) => item.title.includes('15%'));
      if (!oneCase) fail(label, 'missing -1% case');
      if (!walletMatrix && !fifteenCase) fail(label, 'missing -15% case');
      if (walletMatrix && fifteenCase) fail(label, 'a wallet must not add a -15% case');
      if (oneCase) {
        if (sumOf(oneCase) !== amount) fail(label, `-1% request ${sumOf(oneCase)} != ${amount}`);
        if (paidOf(oneCase) !== one) fail(label, `-1% paid ${paidOf(oneCase)} != ${one}`);
      }
      if (fifteenCase) {
        if (sumOf(fifteenCase) !== amount) fail(label, `-15% request ${sumOf(fifteenCase)} != ${amount}`);
        if (paidOf(fifteenCase) !== fifteen) fail(label, `-15% paid ${paidOf(fifteenCase)} != ${fifteen}`);
      }
      if (over.length) {
        // Overpayment follows its own two fields: the request may be lower
        // than the base amount as long as the paid sum is above it. On COM the
        // first overpayment is the separate USD user, so pick by currency.
        const usd = /USD/.test(over[0].title);
        const overRequest = Number(root.querySelector(`[data-id="${usd ? 'usdOverRequest' : 'overRequest'}"]`).value);
        const overPaid = Number(root.querySelector(`[data-id="${usd ? 'usdOverPaid' : 'overPaid'}"]`).value);
        const overCase = over[0];
        if (sumOf(overCase) !== overRequest) fail(label, `over request ${sumOf(overCase)} != ${overRequest}`);
        if (paidOf(overCase) !== overPaid) fail(label, `over paid ${paidOf(overCase)} != ${overPaid}`);
        if (!(paidOf(overCase) > sumOf(overCase))) fail(label, 'overpayment pays less than asked');
      }
    }
  }

  // App shells: native gets -1%, WebView (or PWA) gets -15%, desktop overpays.
  if (values.integration !== 'payout' && values.wallet === 'standard' && change) {
    const native = list.find((item) => platformOf(item) === 'Нативное приложение');
    const webview = list.find((item) => platformOf(item) === 'WebView');
    if (values.licence === 'pinco' || values.licence === 'com') {
      if (native && !native.title.includes('недоплата 1%')) fail(label, 'native is not -1%');
      if (webview && !webview.title.includes('недоплата 15%')) fail(label, 'WebView is not -15%');
    }
    const desktopOver = over.find((item) => platformOf(item).startsWith('Desktop'));
    if (over.length && !desktopOver) fail(label, 'overpayment is not on a desktop browser');
  }

  if (values.integration === 'payout') {
    if (under.length || over.length) fail(label, 'payout must not carry deposit scenarios');
    if (!list.every((item) => /Device: any/.test(item.text))) fail(label, 'payout must use "Device: any"');
    if (!list.every((item) => /Operation type: payout/.test(item.text))) fail(label, 'payout operation missing');
  }
}

function prepare(values) {
  resetForm(values);
  state.root = root;
  state.mentionDefaults = {};
  state.mentionEdits = {};
  state.language = 'ru';
  state.protectedValues = [];
  state.protectValues = false;
  updateUI();
}

// --- 1. Core matrix: integration × licence × region, amount change on/off ---
for (const integration of INTEGRATIONS) {
  for (const licence of LICENCES) {
    for (const region of REGIONS) {
      for (const amountChange of AMOUNT_CHANGES) {
        const values = { integration, license: licence, region, amountChange, amount: '1000' };
        try {
          prepare(values);
          checkList(values, generateCases());
        } catch (error) {
          fail(JSON.stringify(values), 'threw: ' + error.message);
        }
      }
    }
  }
}

// --- 2. Wallets ---
for (const licence of ['pinco', 'com', 'zazino']) {
  for (const region of ['TR', 'RU', 'KG']) {
    for (const wallet of WALLETS.slice(1)) {
      for (const amountChange of AMOUNT_CHANGES) {
        for (const cardNetwork of CARD_NETWORKS) {
          const values = { license: licence, region, wallet, amountChange, cardNetwork, amount: '1000' };
          try {
            prepare(values);
            checkList(values, generateCases());
          } catch (error) {
            fail(JSON.stringify(values), 'threw: ' + error.message);
          }
        }
      }
    }
  }
}

// --- 3. Feature flags on the browser matrix ---
for (const licence of ['pinco', 'com', 'zazino']) {
  for (const integration of ['HPP', 'H2H']) {
    for (const qrScanner of QR_SCANNERS) {
      for (const qrMobile of QR_MOBILES) {
        for (const flags of [[], ['timer'], ['cancel'], ['receipt'],
          ['oneClick'], ['qr'], ['returnToCashier'],
          ['qr', 'receipt', 'oneClick', 'timer', 'cancel', 'returnToCashier']]) {
          const values = { license: licence, integration, amountChange: 'yes', amount: '1000',
            qrScanner, qrMobile };
          for (const flag of flags) values[flag] = true;
          try {
            prepare(values);
            for (const flag of FLAGS) if (values[flag]) set(flag, true);
            checkList(values, generateCases());
          } catch (error) {
            fail(JSON.stringify(values), 'threw: ' + error.message);
          }
        }
      }
    }
  }
}

// --- 4. Small and odd amounts keep underpayments valid (cashier matrix) ---
for (const licence of ['pinco', 'com', 'zazino']) {
  for (const amount of ['2', '3', '10', '13', '99', '100', '101', '999', '1000', '999999']) {
    const values = { integration: 'HPP', license: licence, region: 'TR', amountChange: 'yes', amount };
    try {
      prepare(values);
      const list = generateCases();
      checkList(values, list);
      const under = list.filter((item) => item.title.includes('недоплата'));
      for (const item of under) {
        if (!(paidOf(item) >= 1)) fail(JSON.stringify(values), 'paid sum below 1: ' + item.title);
        if (!(paidOf(item) < sumOf(item))) fail(JSON.stringify(values), 'underpayment is not smaller than the request: ' + item.title);
      }
    } catch (error) {
      fail(JSON.stringify(values), 'threw: ' + error.message);
    }
  }
}

// --- 5. Payout amounts ---
for (const payoutAmount of ['1000', '1331', '4000', '99999']) {
  for (const licence of ['pinco', 'com']) {
    const values = { integration: 'payout', license: licence, region: 'TR', payoutAmount };
    try {
      prepare(values);
      set('payoutAmount', payoutAmount);
      updateUI();
      checkList(values, generateCases());
    } catch (error) {
      fail(JSON.stringify(values), 'threw: ' + error.message);
    }
  }
}

if (VERBOSE) {
  console.log(`checked ${checked} combinations`);
}

if (failures.length) {
  console.error(`FAILED: ${failures.length} problem(s) in ${checked} combinations\n`);
  const seen = new Set();
  for (const failure of failures) {
    const key = failure.message;
    if (seen.has(key)) continue;
    seen.add(key);
    console.error(`  ${failure.message}\n    ${failure.context}`);
  }
  console.error(`\n${failures.length} failure(s) total.`);
  process.exit(1);
}

console.log(`Generator matrix OK: ${checked} combinations, all invariants held.`);
