export type SplitMode =
  | "by_family_auto"
  | "selected"
  | "custom_weights"
  | "exact_amounts";

export interface GroupDTO {
  id: number;
  title: string;
  default_timezone: string;
}

export interface AccessibleGroupDTO {
  id: number;
  title: string;
  default_timezone: string;
  is_admin: boolean;
  active_trip_id: number | null;
  active_trip_name: string | null;
  trips_count: number;
}

export interface MyGroupsResponse {
  user_id: number;
  display_name: string;
  groups: AccessibleGroupDTO[];
}

export interface ViewerDTO {
  user_id: number;
  display_name: string;
  is_admin: boolean;
}

export interface TripSummaryDTO {
  id: number;
  name: string;
  status: "active" | "closed";
  timezone: string;
  start_at: number;
  end_at: number | null;
  inactivity_reminder_days: number;
}

export interface BootstrapResponse {
  group: GroupDTO;
  viewer: ViewerDTO;
  active_trip_id: number | null;
  initial_expense_id: number | null;
  trips: TripSummaryDTO[];
}

export interface PeriodDTO {
  id: number;
  persons_x100: number;
  start_at: number;
  end_at: number | null;
}

export interface MemberDTO {
  id: number;
  user_id: number;
  display_name: string;
  is_active: boolean;
  current_persons_x100: number | null;
  periods_version: number;
  periods: PeriodDTO[];
  paid_kopecks: number;
  share_kopecks: number;
  balance_kopecks: number;
}

export interface ExpenseShareDTO {
  member_id: number;
  weight_x100: number | null;
  amount_kopecks: number | null;
}

export interface ExpenseDTO {
  id: number;
  trip_id: number;
  payer_member_id: number;
  payer_name: string;
  created_by_user_id: number;
  creator_name: string;
  amount_kopecks: number;
  description: string;
  spent_at: number;
  split_mode: SplitMode;
  version: number;
  shares: ExpenseShareDTO[];
  allocations: Record<number, number>;
  weights_x100: Record<number, number>;
  has_receipt_photo: boolean;
  can_edit: boolean;
  needs_review: boolean;
}

export interface TransferDTO {
  from_member_id: number;
  from_name: string;
  to_member_id: number;
  to_name: string;
  amount_kopecks: number;
}

export interface TripDetailResponse {
  trip: TripSummaryDTO;
  viewer_member_id: number | null;
  viewer_is_active: boolean;
  total_kopecks: number;
  members: MemberDTO[];
  expenses: ExpenseDTO[];
  transfers: TransferDTO[];
}

export interface CreateTripRequest {
  name: string;
  timezone?: string | null;
  copy_from_trip_id?: number | null;
}

export interface UpdateTripRequest {
  name?: string | null;
  timezone?: string | null;
  inactivity_reminder_days?: number | null;
}

export interface JoinTripRequest {
  persons_x100: number;
  start_mode?: "trip_start" | "now";
  display_name?: string | null;
}

export interface PeriodInputDTO {
  persons_x100: number;
  start_at: number;
  end_at?: number | null;
}

export interface UpdateMemberRequest {
  display_name?: string | null;
  periods?: PeriodInputDTO[] | null;
  expected_periods_version?: number | null;
}

export interface ExpenseShareInputDTO {
  member_id: number;
  weight_x100?: number | null;
  amount_kopecks?: number | null;
}

export interface CreateExpenseRequest {
  payer_member_id: number;
  amount_kopecks: number;
  description: string;
  spent_at?: number | null;
  split_mode?: SplitMode;
  shares?: ExpenseShareInputDTO[];
  idempotency_key: string;
  needs_review?: boolean;
}

export interface UpdateExpenseRequest {
  expected_version: number;
  payer_member_id: number;
  amount_kopecks: number;
  description: string;
  spent_at: number;
  split_mode: SplitMode;
  shares?: ExpenseShareInputDTO[];
  needs_review?: boolean;
}
