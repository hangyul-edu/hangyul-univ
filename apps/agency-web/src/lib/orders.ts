/** What an order bought, in the operator's language: the plan, or the add-on — never the plan an add-on extends. */
import { ADD_ON_BY_CODE, PLAN_BY_CODE, type AddOnCode, type AgencyOrderRow, type PlanCode } from '@hangyul/types';

type T = (k: string, o?: Record<string, unknown>) => string;

export function orderService(t: T, o: Pick<AgencyOrderRow, 'kind' | 'product_code' | 'product_name' | 'add_on_code'>): string {
  if (o.kind === 'ADD_ON') {
    const d = o.add_on_code ? ADD_ON_BY_CODE[o.add_on_code as AddOnCode] : undefined;
    return d ? t(`common:v29.addon.item.${d.slug}`) : t('common:v29.pricing.addons.title');
  }
  const plan = PLAN_BY_CODE[o.product_code as PlanCode];
  return plan ? t(`common:v29.pricing.${plan.slug}.name`, { defaultValue: o.product_name }) : o.product_name;
}
