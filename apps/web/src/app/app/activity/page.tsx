// Pages under /app render only after the client-side session check, so they are opted out of
// instant-navigation validation (the session gate intentionally withholds the segment).
import View from "./view";

export const instant = false;

export default function Page() {
  return <View />;
}
