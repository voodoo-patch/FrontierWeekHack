exports.serialize = (customerId, { displayName } = {}) =>
  JSON.stringify({ customerId, displayName: displayName === null ? undefined : displayName });
