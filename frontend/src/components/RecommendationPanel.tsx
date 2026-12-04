import { AlertIcon, CheckIcon } from "./Icons";
import type { TripPlan } from "../lib/types";

interface Props {
  plan: TripPlan;
}

export default function RecommendationPanel({ plan }: Props) {
  const route = plan.routes[plan.recommended_index];
  const blocked = route ? !route.risk.is_drivable : false;

  return (
    <div className={`recommend${blocked ? " recommend--blocked" : ""}`}>
      <div className="recommend__eyebrow">
        {blocked ? <AlertIcon size={13} /> : <CheckIcon size={13} />}
        {blocked ? "No safe option" : "Recommended route"}
      </div>
      <p className="recommend__headline">{plan.recommendation.headline}</p>
      <ul className="recommend__reasons">
        {plan.recommendation.reasons.map((reason) => (
          <li key={reason}>
            <span />
            <span>{reason}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
