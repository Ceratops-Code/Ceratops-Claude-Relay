package com.ceratops.clauderelay;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.hardware.Camera;
import android.os.Bundle;
import android.text.InputType;
import android.view.Gravity;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import com.google.zxing.BinaryBitmap;
import com.google.zxing.PlanarYUVLuminanceSource;
import com.google.zxing.common.HybridBinarizer;
import com.google.zxing.qrcode.QRCodeReader;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONArray;
import org.json.JSONObject;

public final class MainActivity extends Activity {
    private final ExecutorService jobs = Executors.newFixedThreadPool(3);
    private final int ink = Color.rgb(28, 44, 54);
    private final int teal = Color.rgb(0, 103, 97);
    private LinearLayout page;
    private TextView status;
    private RelayClient relay;
    private Camera camera;
    private String session;
    private boolean running;
    private Button send;
    private Button stop;
    private int screen;
    private AlertDialog permission;
    private Runnable back;

    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        getWindow().setStatusBarColor(ink);
        getWindow().setNavigationBarColor(ink);
        page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setBackgroundColor(Color.rgb(246, 248, 247));
        int margin = Math.round(18 * getResources().getDisplayMetrics().density);
        page.setPadding(margin, margin, margin, margin);
        page.setOnApplyWindowInsetsListener((view, insets) -> {
            view.setPadding(margin + insets.getSystemWindowInsetLeft(),
                margin + insets.getSystemWindowInsetTop(), margin + insets.getSystemWindowInsetRight(),
                margin + insets.getSystemWindowInsetBottom());
            return insets;
        });
        setContentView(page);
        String config = getPreferences(MODE_PRIVATE).getString("pairing", "");
        if (config.isEmpty()) showPairing();
        else {
            try {
                relay = new RelayClient(new JSONObject(config));
                showSessions();
            } catch (Exception e) {
                showPairing();
                status.setText("Pair again to restore the connection.");
            }
        }
    }

    private TextView label(LinearLayout target, String text, int size, int color) {
        TextView view = new TextView(this);
        view.setText(text);
        view.setTextColor(color);
        view.setTextSize(size);
        view.setPadding(0, 12, 0, 12);
        target.addView(view);
        return view;
    }

    private Button button(LinearLayout target, String text, Runnable action) {
        Button view = new Button(this);
        view.setText(text);
        view.setAllCaps(false);
        view.setTextSize(16);
        view.setGravity(Gravity.CENTER);
        view.setTextColor(Color.WHITE);
        view.setBackgroundTintList(android.content.res.ColorStateList.valueOf(teal));
        view.setOnClickListener(v -> action.run());
        target.addView(view);
        return view;
    }

    private LinearLayout layout(String title) {
        screen++;
        page.removeAllViews();
        label(page, title, 24, ink).setTypeface(Typeface.DEFAULT_BOLD);
        status = label(page, "", 14, teal);
        ScrollView scroll = new ScrollView(this);
        LinearLayout content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        scroll.addView(content);
        page.addView(scroll, new LinearLayout.LayoutParams(-1, 0, 1));
        return content;
    }

    private void showPairing() {
        LinearLayout body = layout("Ceratops Claude Relay");
        back = this::finish;
        label(body, "Start the PC relay and scan the QR code on its screen.", 17, ink);
        button(body, "Scan QR code", () -> {
            if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                scanPairingCode();
            } else requestPermissions(new String[]{Manifest.permission.CAMERA}, 1);
        });
    }

    @Override public void onRequestPermissionsResult(int request, String[] permissions, int[] results) {
        if (request == 1 && results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) {
            scanPairingCode();
        } else status.setText("Camera permission is required to scan the code.");
    }

    @SuppressWarnings("deprecation")
    private void scanPairingCode() {
        layout("Scan the relay code");
        back = this::showPairing;
        SurfaceView preview = new SurfaceView(this);
        page.removeViewAt(2);
        page.addView(preview, new LinearLayout.LayoutParams(-1, 0, 1));
        button(page, "Cancel", this::showPairing);
        int current = screen;
        preview.getHolder().addCallback(new SurfaceHolder.Callback() {
            public void surfaceCreated(SurfaceHolder holder) {
                try {
                    camera = Camera.open();
                    camera.setDisplayOrientation(90);
                    Camera.Parameters parameters = camera.getParameters();
                    if (parameters.getSupportedFocusModes().contains(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE)) {
                        parameters.setFocusMode(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE);
                        camera.setParameters(parameters);
                    }
                    camera.setPreviewDisplay(holder);
                    camera.startPreview();
                    Camera.Size size = camera.getParameters().getPreviewSize();
                    camera.setPreviewCallback((frame, source) -> {
                        if (screen != current) return;
                        try {
                            PlanarYUVLuminanceSource image = new PlanarYUVLuminanceSource(
                                frame, size.width, size.height, 0, 0, size.width, size.height, false);
                            String text = new QRCodeReader().decode(new BinaryBitmap(new HybridBinarizer(image))).getText();
                            JSONObject code = new JSONObject(text);
                            source.setPreviewCallback(null);
                            savePairing(code);
                        } catch (com.google.zxing.ReaderException ignored) {
                            // The next frame may contain a focused QR code.
                        } catch (Exception e) {
                            status.setText("Scan the code displayed by the PC relay.");
                        }
                    });
                } catch (Exception e) {
                    status.setText("Camera unavailable.");
                }
            }
            public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) {}
            public void surfaceDestroyed(SurfaceHolder holder) {
                if (camera != null) {
                    camera.release();
                    camera = null;
                }
            }
        });
    }

    private void savePairing(JSONObject code) {
        layout("Connecting to PC");
        back = () -> {};
        status.setText(code.optString("address"));
        jobs.execute(() -> {
            try {
                RelayClient candidate = new RelayClient(code);
                JSONObject reply = candidate.connect(code.getString("code"));
                code.remove("code");
                code.put("token", reply.getString("token"));
                if (!getPreferences(MODE_PRIVATE).edit().putString("pairing", code.toString()).commit()) {
                    throw new java.io.IOException("Could not save pairing.");
                }
                runOnUiThread(() -> {
                    if (isDestroyed()) return;
                    try {
                        relay = new RelayClient(code);
                        showSessions();
                    } catch (Exception e) {
                        showPairing();
                        status.setText(e.getMessage());
                    }
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    showPairing();
                    status.setText("Pairing failed. " + e.getMessage());
                });
            }
        });
    }

    private void showSessions() {
        LinearLayout body = layout("Claude Code");
        back = this::finish;
        status.setText("Loading local sessions…");
        button(page, "Refresh", this::showSessions);
        button(page, "Unpair phone", () -> new AlertDialog.Builder(this)
            .setTitle("Unpair this phone?")
            .setMessage("Restart the PC relay to get a new QR code. If its address changed, forget the old pairing here.")
            .setNegativeButton("Cancel", null)
            .setNeutralButton("Forget on phone", (d, w) -> {
                getPreferences(MODE_PRIVATE).edit().remove("pairing").apply();
                relay.close();
                relay = null;
                showPairing();
            })
            .setPositiveButton("Unpair", (d, w) -> jobs.execute(() -> {
                try {
                    relay.request("/unpair", new JSONObject());
                    getPreferences(MODE_PRIVATE).edit().remove("pairing").commit();
                    runOnUiThread(() -> {
                        relay.close();
                        relay = null;
                        showPairing();
                    });
                } catch (Exception e) {
                    runOnUiThread(() -> status.setText("Could not unpair. " + e.getMessage()));
                }
            })).show());
        int current = screen;
        jobs.execute(() -> {
            try {
                JSONObject response = relay.request("/sessions", new JSONObject());
                JSONArray projects = response.getJSONArray("projects");
                JSONArray sessions = response.getJSONArray("sessions");
                runOnUiThread(() -> {
                    if (current != screen) return;
                    status.setText("Local sessions on your PC");
                    for (int i = 0; i < projects.length(); i++) {
                        String path = projects.optString(i);
                        label(body, path, 15, ink);
                        button(body, "New conversation", () -> showConversation(path, null));
                        for (int j = 0; j < sessions.length(); j++) {
                            JSONObject entry = sessions.optJSONObject(j);
                            if (!path.equals(entry.optString("project"))) continue;
                            TextView row = label(body, entry.optString("title"), 17, teal);
                            row.setPadding(0, 30, 0, 30);
                            row.setMaxLines(3);
                            row.setOnClickListener(v -> showConversation(path, entry.optString("id")));
                        }
                    }
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (screen == current) status.setText(e.getMessage());
                });
            }
        });
    }

    private void showConversation(String project, String id) {
        LinearLayout body = layout("Conversation");
        session = id;
        status.setText(project);
        int current = screen;
        ScrollView scroll = (ScrollView) body.getParent();
        EditText input = new EditText(this);
        input.setHint("Message Claude");
        input.setTextColor(ink);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        input.setMaxLines(5);
        page.addView(input);
        send = button(page, "Send", () -> sendMessage(project, input, body));
        stop = button(page, "Stop", () -> {
            String active = session;
            if (active == null) return;
            jobs.execute(() -> {
                try {
                    relay.request("/cancel", new JSONObject().put("id", active));
                } catch (Exception e) {
                    runOnUiThread(() -> status.setText(e.getMessage()));
                }
            });
        });
        stop.setVisibility(View.GONE);
        back = () -> {
            if (running) status.setText("Stop the current turn before leaving.");
            else showSessions();
        };
        button(page, "Sessions", back);
        if (id == null) return;
        send.setEnabled(false);
        jobs.execute(() -> {
            try {
                JSONObject request = new JSONObject().put("project", project).put("id", id);
                JSONArray history = relay.request("/history", request).getJSONArray("messages");
                runOnUiThread(() -> {
                    if (current != screen) return;
                    for (int i = 0; i < history.length(); i++) {
                        JSONObject message = history.optJSONObject(i);
                        boolean user = message.optString("role").equals("user");
                        label(body, user ? "You" : "Claude", 14, teal);
                        label(body, message.optString("text"), 17, ink).setTextIsSelectable(true);
                    }
                    send.setEnabled(true);
                    scroll.post(() -> scroll.fullScroll(View.FOCUS_DOWN));
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (screen == current) status.setText(e.getMessage());
                });
            }
        });
    }

    private void sendMessage(String project, EditText input, LinearLayout body) {
        String prompt = input.getText().toString();
        if (running || prompt.trim().isEmpty()) return;
        running = true;
        int current = screen;
        String previous = session;
        send.setEnabled(false);
        input.setText("");
        label(body, "You", 14, teal);
        label(body, prompt, 17, ink);
        label(body, "Claude", 14, teal);
        TextView answer = label(body, "", 17, ink);
        answer.setTextIsSelectable(true);
        ScrollView scroll = (ScrollView) body.getParent();
        status.setText("Connecting…");
        jobs.execute(() -> {
            try {
                JSONObject request = new JSONObject().put("project", project).put("id", previous).put("prompt", prompt);
                relay.stream("/turn", request, event -> runOnUiThread(() -> {
                    if (current != screen) return;
                    switch (event.optString("type")) {
                        case "start":
                            session = event.optString("id");
                            stop.setVisibility(View.VISIBLE);
                            status.setText("Working…");
                            break;
                        case "text":
                            answer.append(event.optString("text"));
                            scroll.post(() -> scroll.fullScroll(View.FOCUS_DOWN));
                            break;
                        case "permission":
                            showPermission(event);
                            break;
                        case "error":
                            status.setText(event.optString("message"));
                            break;
                        case "cancelled":
                            status.setText("Stopped");
                            break;
                        case "done":
                            status.setText(project);
                            send.setEnabled(true);
                            break;
                    }
                }));
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (current == screen) status.setText(e.getMessage());
                });
            } finally {
                runOnUiThread(() -> {
                    if (current != screen) return;
                    running = false;
                    stop.setVisibility(View.GONE);
                    if (permission != null) permission.dismiss();
                });
            }
        });
    }

    private void showPermission(JSONObject event) {
        String active = session;
        java.util.function.Consumer<Boolean> respond = allow -> jobs.execute(() -> {
            try {
                relay.request("/permission", new JSONObject().put("id", active)
                    .put("request", event.getString("id")).put("allow", allow));
            } catch (Exception e) {
                runOnUiThread(() -> status.setText(e.getMessage()));
            }
        });
        permission = new AlertDialog.Builder(this)
            .setTitle("Allow " + event.optString("tool") + "?")
            .setMessage(event.optJSONObject("input").toString())
            .setPositiveButton("Allow once", (d, w) -> respond.accept(true))
            .setNegativeButton("Deny", (d, w) -> respond.accept(false))
            .setOnCancelListener(d -> respond.accept(false))
            .show();
    }

    @Override public void onBackPressed() {
        back.run();
    }

    @Override protected void onDestroy() {
        screen++;
        if (permission != null) permission.dismiss();
        if (relay != null) relay.close();
        jobs.shutdownNow();
        super.onDestroy();
    }
}
