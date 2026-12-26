// Pi has one retry count for every error. pi-setup.py sets it to a week for spent quota; this stops any other error after 8 retries.
const QUOTA = /^429\b|\(429\)|rate_limit_error|model_cooldown|usage_limit_reached/;

export default function (pi) {
  let failures = 0;
  pi.on('message_end', ({ message }) => {
    if (message.role !== 'assistant') return;
    if (message.stopReason !== 'error') {
      failures = 0;
      return;
    }
    const text = message.errorMessage ?? '';
    if (QUOTA.test(text)) {
      // Fixed text: Pi gives up at once when an upstream reply mentions "billing" or "quota exceeded".
      const reset = text.match(/"reset_time":"([^"]+)"/);
      return { message: { ...message, errorMessage: `429 rate limit: quota is used up, waiting for the reset${reset ? ` in ${reset[1]}` : ''}` } };
    }
    if (++failures <= 8) return;
    failures = 0;
    // "out of budget" is a phrase Pi never retries.
    return { message: { ...message, errorMessage: `Stopped after 8 retries (retries out of budget): ${text}` } };
  });
}
