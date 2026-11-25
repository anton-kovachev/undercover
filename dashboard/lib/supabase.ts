import { createClient, type SupabaseClient } from "@supabase/supabase-js";

const supabaseUrl: string =
  process.env.NEXT_PUBLIC_SUPABASE_URL ??
  process.env.VITE_SUPABASE_URL ??
  process.env.SUPABASE_URL ??
  "";
const supabasePublishableKey: string =
  process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY ??
  process.env.VITE_SUPABASE_PUBLISHABLE_KEY ??
  process.env.SUPABASE_PUBLISHABLE_KEY ??
  "";

export const authConfigured: boolean =
  supabaseUrl.length > 0 && supabasePublishableKey.length > 0;

export const authConfigurationMessage: string =
  "Set NEXT_PUBLIC_SUPABASE_URL and NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY " +
  "before starting the dashboard.";

export const supabase: SupabaseClient | null = authConfigured
  ? createClient(supabaseUrl, supabasePublishableKey)
  : null;
