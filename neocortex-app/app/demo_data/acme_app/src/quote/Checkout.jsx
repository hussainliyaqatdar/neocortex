import { track } from '../analytics/track';

export function Checkout({ quote }) {
  async function handlePayClick(method) {
    try {
      await takePayment(quote, method);
      track('policy_purchased', { payment_method: method });
    } catch (error) {
      track('payment_failed', { error_code: error.code, payment_method: method });
    }
  }
  return <button onClick={() => handlePayClick('card')}>Pay and start cover</button>;
}
