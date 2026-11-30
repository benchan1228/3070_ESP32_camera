package com.sentinel.vision.alerts;

import android.app.Activity;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.os.Build;
import android.view.Gravity;
import android.view.View;
import android.view.Window;
import android.view.WindowInsets;
import android.widget.ImageButton;
import android.widget.LinearLayout;
import android.widget.TextView;

final class PhoneShell {
    private final Activity activity;
    static final int INK = 0xff252525;
    static final int ACCENT = 0xffec3059;

    PhoneShell(Activity activity) {
        this.activity = activity;
    }

    int dp(int value) {
        return Math.round(activity.getResources().getDisplayMetrics().density * value);
    }

    void fitSystemBars(LinearLayout root) {
        Window window = activity.getWindow();
        window.setStatusBarColor(Color.TRANSPARENT);
        window.setNavigationBarColor(Color.TRANSPARENT);
        if (Build.VERSION.SDK_INT >= 29) {
            window.setNavigationBarContrastEnforced(false);
            window.setStatusBarContrastEnforced(false);
        }
        int flags = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
        if (Build.VERSION.SDK_INT >= 30) {
            window.setDecorFitsSystemWindows(false);
        } else {
            flags |= View.SYSTEM_UI_FLAG_LAYOUT_STABLE | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                    | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION;
        }
        window.getDecorView().setSystemUiVisibility(flags);
        root.setOnApplyWindowInsetsListener((v, insets) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                Insets safe = insets.getInsets(WindowInsets.Type.systemBars()
                        | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                v.setPadding(safe.left, safe.top, safe.right, safe.bottom);
                return WindowInsets.CONSUMED;
            }
            v.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets.consumeSystemWindowInsets();
        });
    }

    LinearLayout toolbar(Runnable home, Runnable alerts, Runnable connection) {
        LinearLayout bar = new LinearLayout(activity);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setMinimumHeight(dp(56));
        bar.setPadding(dp(10), dp(2), dp(8), dp(2));
        TextView brand = new TextView(activity);
        brand.setId(1021);
        brand.setGravity(Gravity.CENTER_VERTICAL);
        brand.setMinimumHeight(dp(48));
        brand.setPadding(dp(6), dp(2), dp(6), dp(2));
        brand.setText("sentinel");
        brand.setTextColor(ACCENT);
        brand.setTextSize(23);
        brand.setTypeface(Typeface.create("sans-serif-medium", Typeface.BOLD));
        Drawable icon = activity.getDrawable(R.drawable.monitor_home);
        icon.setBounds(0, 0, dp(25), dp(25));
        brand.setCompoundDrawablesRelative(icon, null, null, null);
        brand.setCompoundDrawablePadding(dp(8));
        brand.setContentDescription("Dashboard");
        brand.setTooltipText("Dashboard");
        brand.setBackground(background(Color.WHITE));
        brand.setFocusable(true);
        brand.setOnClickListener(v -> home.run());
        bar.addView(brand, new LinearLayout.LayoutParams(0, -2, 1));
        bar.addView(action("Alerts", 1020, R.drawable.monitor_alerts, alerts));
        bar.addView(action("Connection", 1001, R.drawable.monitor_connection, connection));
        return bar;
    }

    private ImageButton action(String label, int id, int icon, Runnable callback) {
        ImageButton button = new ImageButton(activity);
        button.setId(id);
        button.setContentDescription(label);
        button.setTooltipText(label);
        button.setImageResource(icon);
        button.setPadding(dp(12), dp(12), dp(12), dp(12));
        button.setBackground(background(Color.WHITE));
        button.setOnClickListener(v -> callback.run());
        button.setLayoutParams(new LinearLayout.LayoutParams(dp(48), dp(48)));
        return button;
    }

    Drawable background(int color) {
        GradientDrawable surface = new GradientDrawable();
        surface.setColor(color);
        surface.setCornerRadius(dp(12));
        return new RippleDrawable(ColorStateList.valueOf(0x22000000), surface, null);
    }
}
