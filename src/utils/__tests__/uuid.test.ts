import { uuidv7 } from 'src/utils/uuid';

describe('uuidv7', () => {
  it('carries its time, version and variant', () => {
    expect(uuidv7(0x0199b1c40123)).toMatch(
      /^0199b1c4-0123-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/,
    );
  });

  it('does not repeat within a millisecond', () => {
    expect(uuidv7(1)).not.toBe(uuidv7(1));
  });
});
