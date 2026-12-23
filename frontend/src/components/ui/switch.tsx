import * as React from "react";
import * as SwitchPrimitive from "@radix-ui/react-switch";
import { cn } from "../../lib/utils";

export const Switch = React.forwardRef<
  React.ElementRef<typeof SwitchPrimitive.Root>,
  React.ComponentPropsWithoutRef<typeof SwitchPrimitive.Root>
>(({ className, ...props }, ref) => (
  <SwitchPrimitive.Root
    ref={ref}
    className={cn(
      "peer inline-flex h-7 w-[50px] shrink-0 cursor-pointer items-center rounded-full border border-white/25 p-0.5 shadow-[inset_0_2px_4px_rgba(0,0,0,0.22)] transition-all duration-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-400/75 disabled:cursor-not-allowed disabled:opacity-45 data-[state=checked]:bg-gradient-to-r data-[state=checked]:from-emerald-400 data-[state=checked]:to-teal-500 data-[state=checked]:shadow-[inset_0_1px_2px_rgba(255,255,255,0.4),0_0_16px_rgba(16,185,129,0.45)] data-[state=unchecked]:bg-slate-400/35 dark:data-[state=unchecked]:bg-white/10",
      className,
    )}
    {...props}
  >
    <SwitchPrimitive.Thumb
      className={cn(
        "pointer-events-none block h-6 w-6 rounded-full bg-gradient-to-b from-white to-slate-100 shadow-[0_2px_8px_rgba(15,23,42,0.35),inset_0_1px_0.5px_rgba(255,255,255,1)] ring-0 transition-transform duration-300 ease-[cubic-bezier(0.34,1.56,0.64,1)] data-[state=checked]:translate-x-[22px] data-[state=unchecked]:translate-x-0",
      )}
    />
  </SwitchPrimitive.Root>
));
Switch.displayName = SwitchPrimitive.Root.displayName;
