/** A parsed contract version, MAJOR.MINOR.PATCH. */
export interface ContractVersion {
  readonly major: number;
  readonly minor: number;
  readonly patch: number;
}

// At most 15 digits per part, so `Number` holds each part exactly and two
// different versions never parse to the same numbers (CONTRACT.md §1.3).
const VERSION =
  /^(0|[1-9][0-9]{0,14})\.(0|[1-9][0-9]{0,14})\.(0|[1-9][0-9]{0,14})$/;

/**
 * Parses a contract version string (CONTRACT.md §1.3).
 *
 * @param version - A string such as `0.1.0`.
 * @returns The parsed version, or undefined when the string is malformed,
 *   including a part longer than 15 digits.
 */
export function parseContractVersion(
  version: string,
): ContractVersion | undefined {
  const match = VERSION.exec(version);
  if (match === null) return undefined;
  const [major, minor, patch] = match.slice(1).map(Number) as [
    number,
    number,
    number,
  ];
  return { major, minor, patch };
}

/**
 * Tells whether two contract versions are compatible (CONTRACT.md §1.4): while
 * the contract is 0.x they must share MAJOR.MINOR, from 1.0.0 on only MAJOR.
 *
 * @param a - One version string.
 * @param b - The other version string.
 * @returns False when either string is malformed or they are incompatible.
 */
export function isCompatibleContract(a: string, b: string): boolean {
  const left = parseContractVersion(a);
  const right = parseContractVersion(b);
  if (left === undefined || right === undefined) return false;
  if (left.major !== right.major) return false;
  return left.major > 0 || left.minor === right.minor;
}
