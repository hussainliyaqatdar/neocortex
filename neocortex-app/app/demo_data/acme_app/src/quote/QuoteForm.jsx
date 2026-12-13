import { track } from '../analytics/track';

// The first step of buying a policy: the visitor asks for a price.
export function QuoteForm({ product }) {
  async function onSubmitDetails(values) {
    const quote = await requestQuote(product, values);
    track('quote_completed', { product, premium_estimate: quote.premium });
  }

  return (
    <form onSubmit={onSubmitDetails}>
      <button type="button" onClick={() => track('quote_started', { product })}>Get my price</button>
      <button type="submit">See quote</button>
    </form>
  );
}
