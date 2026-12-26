// Desktop 2.0.15 used Encoding before Effect 4 introduced the separate Base64 module.
import { Base64 } from "effect/encoding"

export { Effect } from "effect"
export const Encoding = { encodeBase64: Base64.encode }
