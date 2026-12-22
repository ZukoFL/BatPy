package ua.batpy;

import android.Manifest;
import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.Settings;
import android.text.InputType;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.BaseAdapter;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;

import java.io.File;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;

public class MainActivity extends Activity {
    private static final int BG = Color.rgb(15, 24, 21);
    private static final int PANEL = Color.rgb(25, 39, 34);
    private static final int TEXT = Color.rgb(232, 240, 236);
    private static final int DIM = Color.rgb(150, 170, 161);
    private static final int GREEN = Color.rgb(127, 224, 176);
    private static final int YELLOW = Color.rgb(255, 200, 87);
    private static final int RED = Color.rgb(255, 138, 128);
    private static final int MATCH = ViewGroup.LayoutParams.MATCH_PARENT;
    private static final int WRAP = ViewGroup.LayoutParams.WRAP_CONTENT;

    private SharedPreferences prefs;
    private File folder;
    private final List<File> files = new ArrayList<>();
    private final LinkedHashSet<String> selected = new LinkedHashSet<>();

    // екран зі списком
    private FilesAdapter adapter;
    private ListView list;
    private TextView pathView;
    private TextView empty;
    private LinearLayout selectionBar;
    private TextView selectionText;

    // екран консолі
    private ScreenBridge bridge;
    private boolean running;
    private boolean consoleOpen;
    private boolean ready;
    private boolean stick = true;
    private TextView status;
    private TextView output;
    private ScrollView scroll;
    private LinearLayout inputBar;
    private EditText input;
    private TextView stopButton;
    private File lastScript;
    private String lastArgs = "";

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        prefs = getSharedPreferences("batpy", MODE_PRIVATE);
        getWindow().setStatusBarColor(BG);
        getWindow().setNavigationBarColor(BG);
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (consoleOpen) return;
        if (!hasAccess()) {
            ready = false;
            showPermission();
        } else if (!ready) {
            start();
        } else {
            refresh();
        }
    }

    // ------------------------------------------------------------ дозвіл

    private boolean hasAccess() {
        if (Build.VERSION.SDK_INT >= 30) return Environment.isExternalStorageManager();
        return checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE)
                == PackageManager.PERMISSION_GRANTED;
    }

    private void showPermission() {
        LinearLayout box = column();
        box.setGravity(Gravity.CENTER);
        box.setPadding(dp(28), dp(28), dp(28), dp(28));
        TextView title = label("Потрібен доступ до файлів", 22, TEXT);
        title.setGravity(Gravity.CENTER);
        TextView body = label("Без нього застосунок не побачить твої скрипти й файли ігор. "
                + "Увімкни перемикач на наступному екрані та повернися сюди.", 16, DIM);
        body.setGravity(Gravity.CENTER);
        body.setPadding(0, dp(12), 0, dp(24));
        box.addView(title);
        box.addView(body);
        box.addView(button("Надати доступ", GREEN, v -> askAccess()),
                new LinearLayout.LayoutParams(WRAP, dp(48)));
        setContentView(box);
    }

    private void askAccess() {
        if (Build.VERSION.SDK_INT < 30) {
            requestPermissions(new String[]{Manifest.permission.WRITE_EXTERNAL_STORAGE,
                    Manifest.permission.READ_EXTERNAL_STORAGE}, 1);
            return;
        }
        try {
            startActivity(new Intent("android.settings.MANAGE_APP_ALL_FILES_ACCESS_PERMISSION",
                    Uri.parse("package:" + getPackageName())));
        } catch (Exception e) {
            startActivity(new Intent("android.settings.MANAGE_ALL_FILES_ACCESS_PERMISSION"));
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] names, int[] results) {
        if (hasAccess()) {
            if (!ready) start();
        } else if (!shouldShowRequestPermissionRationale(Manifest.permission.WRITE_EXTERNAL_STORAGE)) {
            startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                    Uri.parse("package:" + getPackageName())));
        }
    }

    // ------------------------------------------------------------ список файлів

    private void start() {
        ready = true;
        File home = new File(Environment.getExternalStorageDirectory(), "BatPy");
        if (!home.exists()) {
            try {
                Python.getInstance().getModule("batrun")
                        .callAttr("make_demo", new File(home, "Приклад").getPath());
            } catch (Exception e) {
                toast("Не вдалося створити приклад: " + e.getMessage());
            }
        }
        folder = new File(prefs.getString("folder", home.getPath()));
        if (!folder.isDirectory()) folder = Environment.getExternalStorageDirectory();
        showFiles();
    }

    private void showFiles() {
        consoleOpen = false;
        LinearLayout root = column();

        LinearLayout head = column();
        head.setPadding(dp(16), dp(14), dp(16), dp(10));
        TextView title = label("BatPy", 22, GREEN);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        head.addView(title);
        pathView = label("", 14, DIM);
        pathView.setSingleLine(true);
        pathView.setEllipsize(TextUtils.TruncateAt.START);
        head.addView(pathView);
        root.addView(head);

        empty = label("У цій папці порожньо", 16, DIM);
        empty.setPadding(dp(16), dp(20), dp(16), dp(20));
        root.addView(empty);

        adapter = new FilesAdapter();
        list = new ListView(this);
        list.setDivider(null);
        list.setAdapter(adapter);
        list.setOnItemClickListener((p, v, i, id) -> tap(files.get(i)));
        root.addView(list, new LinearLayout.LayoutParams(MATCH, 0, 1));

        selectionBar = new LinearLayout(this);
        selectionBar.setBackgroundColor(PANEL);
        selectionBar.setGravity(Gravity.CENTER_VERTICAL);
        selectionBar.setPadding(dp(16), dp(8), dp(8), dp(8));
        selectionText = label("", 14, TEXT);
        selectionBar.addView(selectionText, new LinearLayout.LayoutParams(0, WRAP, 1));
        selectionBar.addView(button("Скинути", YELLOW, v -> {
            selected.clear();
            refresh();
        }), new LinearLayout.LayoutParams(WRAP, dp(48)));
        root.addView(selectionBar);

        setContentView(root);
        refresh();
    }

    private void refresh() {
        files.clear();
        if (folder == null) {
            for (File f : getExternalFilesDirs(null)) {
                if (f == null) continue;
                String p = f.getPath();
                int cut = p.indexOf("/Android/");
                if (cut > 0) files.add(new File(p.substring(0, cut)));
            }
            pathView.setText("Пам'ять телефона і картки");
        } else {
            File[] all = folder.listFiles();
            if (all != null) Collections.addAll(files, all);
            Collections.sort(files, (a, b) -> {
                int d = rank(a) - rank(b);
                return d != 0 ? d : a.getName().compareToIgnoreCase(b.getName());
            });
            if (parent() != folder) files.add(0, null);
            pathView.setText(folder.getPath());
        }
        java.util.Iterator<String> it = selected.iterator();
        while (it.hasNext()) if (!new File(it.next()).exists()) it.remove();
        int real = files.size() - (!files.isEmpty() && files.get(0) == null ? 1 : 0);
        empty.setVisibility(real == 0 ? View.VISIBLE : View.GONE);
        selectionBar.setVisibility(selected.isEmpty() ? View.GONE : View.VISIBLE);
        selectionText.setText("Вибрано файлів: " + selected.size()
                + ". Натисни скрипт, щоб запустити його з ними.");
        adapter.notifyDataSetChanged();
    }

    /** Папка вище; null означає список накопичувачів; та сама папка, якщо вище нікуди. */
    private File parent() {
        if (folder == null) return null;
        for (File f : getExternalFilesDirs(null)) {
            if (f != null && f.getPath().startsWith(folder.getPath() + "/Android/")) {
                return getExternalFilesDirs(null).length > 1 ? null : folder;
            }
        }
        File p = folder.getParentFile();
        return p == null ? folder : p;
    }

    private static int rank(File f) {
        return f.isDirectory() ? 0 : isBat(f) ? 1 : isPy(f) ? 2 : 3;
    }

    private static boolean isBat(File f) {
        String n = f.getName().toLowerCase(Locale.ROOT);
        return n.endsWith(".bat") || n.endsWith(".cmd");
    }

    private static boolean isPy(File f) {
        return f.getName().toLowerCase(Locale.ROOT).endsWith(".py");
    }

    private void open(File f) {
        folder = f;
        if (f != null) prefs.edit().putString("folder", f.getPath()).apply();
        refresh();
        list.setSelection(0);
    }

    private void tap(File f) {
        if (f == null) {
            open(parent());
        } else if (f.isDirectory()) {
            open(f);
        } else if (isBat(f) || isPy(f)) {
            run(f, TextUtils.join("\n", selected));
        } else {
            if (!selected.remove(f.getPath())) selected.add(f.getPath());
            refresh();
        }
    }

    private class FilesAdapter extends BaseAdapter {
        @Override
        public int getCount() {
            return files.size();
        }

        @Override
        public Object getItem(int i) {
            return files.get(i);
        }

        @Override
        public long getItemId(int i) {
            return i;
        }

        @Override
        public View getView(int i, View old, ViewGroup parent) {
            LinearLayout row = (LinearLayout) old;
            if (row == null) {
                row = new LinearLayout(MainActivity.this);
                row.setGravity(Gravity.CENTER_VERTICAL);
                row.setMinimumHeight(dp(56));
                row.setPadding(dp(16), dp(6), dp(16), dp(6));
                TextView tag = label("", 12, DIM);
                tag.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
                row.addView(tag, new LinearLayout.LayoutParams(dp(52), WRAP));
                row.addView(label("", 16, TEXT), new LinearLayout.LayoutParams(0, WRAP, 1));
                TextView size = label("", 13, DIM);
                size.setPadding(dp(8), 0, 0, 0);
                row.addView(size);
            }
            TextView tag = (TextView) row.getChildAt(0);
            TextView name = (TextView) row.getChildAt(1);
            TextView size = (TextView) row.getChildAt(2);
            File f = files.get(i);
            boolean on = f != null && selected.contains(f.getPath());
            row.setBackgroundColor(on ? PANEL : Color.TRANSPARENT);
            if (f == null) {
                set(tag, "↑", DIM);
                set(name, "На папку вище", DIM);
                size.setText("");
            } else if (f.isDirectory()) {
                set(tag, "ПАПКА", DIM);
                set(name, folder == null ? f.getPath() : f.getName(), TEXT);
                size.setText("");
            } else {
                set(tag, isBat(f) ? "BAT" : isPy(f) ? "PY" : on ? "✓" : "",
                        isBat(f) ? YELLOW : GREEN);
                set(name, f.getName(), TEXT);
                size.setText(human(f.length()));
            }
            return row;
        }
    }

    // ------------------------------------------------------------ консоль

    private void showConsole(String title) {
        consoleOpen = true;
        LinearLayout root = column();

        LinearLayout head = new LinearLayout(this);
        head.setGravity(Gravity.CENTER_VERTICAL);
        head.setPadding(dp(16), dp(8), dp(8), dp(8));
        LinearLayout names = column();
        TextView name = label(title, 18, TEXT);
        name.setSingleLine(true);
        name.setEllipsize(TextUtils.TruncateAt.MIDDLE);
        names.addView(name);
        status = label("Працює...", 13, YELLOW);
        names.addView(status);
        head.addView(names, new LinearLayout.LayoutParams(0, WRAP, 1));
        head.addView(button("Копіювати", DIM, v -> {
            ClipboardManager cm = (ClipboardManager) getSystemService(CLIPBOARD_SERVICE);
            String all = bridge.getText();
            cm.setPrimaryClip(ClipData.newPlainText("BatPy",
                    all.substring(Math.max(0, all.length() - 60000))));
            toast("Текст скопійовано");
        }), new LinearLayout.LayoutParams(WRAP, dp(48)));
        stopButton = button("Зупинити", RED, v -> stopOrRepeat());
        head.addView(stopButton, new LinearLayout.LayoutParams(WRAP, dp(48)));
        root.addView(head);

        output = label("", 13, TEXT);
        output.setTypeface(Typeface.MONOSPACE);
        output.setTextIsSelectable(true);
        output.setPadding(dp(14), dp(12), dp(14), dp(12));
        scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(Color.BLACK);
        scroll.addView(output);
        stick = true;
        View.OnLayoutChangeListener follow = (v, l, t, r, b, ol, ot, or, ob) -> {
            if (stick) scroll.post(() -> scroll.scrollTo(0, output.getHeight()));
        };
        output.addOnLayoutChangeListener(follow);
        scroll.addOnLayoutChangeListener(follow);
        root.addView(scroll, new LinearLayout.LayoutParams(MATCH, 0, 1));

        inputBar = new LinearLayout(this);
        inputBar.setGravity(Gravity.CENTER_VERTICAL);
        inputBar.setBackgroundColor(PANEL);
        inputBar.setPadding(dp(12), dp(4), dp(8), dp(4));
        input = new EditText(this);
        input.setHint("Відповідь скрипту");
        input.setHintTextColor(DIM);
        input.setTextColor(TEXT);
        input.setTextSize(16);
        input.setSingleLine(true);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        input.setImeOptions(EditorInfo.IME_ACTION_SEND | EditorInfo.IME_FLAG_NO_EXTRACT_UI);
        input.setOnEditorActionListener((v, a, e) -> {
            if (a != EditorInfo.IME_ACTION_SEND) return false;
            send();
            return true;
        });
        inputBar.addView(input, new LinearLayout.LayoutParams(0, WRAP, 1));
        inputBar.addView(button("Ввести", GREEN, v -> send()),
                new LinearLayout.LayoutParams(WRAP, dp(48)));
        root.addView(inputBar);
        setContentView(root);
    }

    private void send() {
        if (!running) return;
        bridge.enter(input.getText().toString());
        input.setText("");
    }

    private void showText(String s) {
        // Якщо користувач прогорнув угору, не повертаємо його донизу
        stick = scroll.getScrollY() + scroll.getHeight() >= output.getHeight() - dp(40);
        output.setText(s);
    }

    private void run(File script, String args) {
        if (running) {
            toast("Попередній скрипт ще зупиняється");
            return;
        }
        running = true;
        lastScript = script;
        lastArgs = args;
        showConsole(script.getName());
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        final ScreenBridge[] me = new ScreenBridge[1];
        final ScreenBridge b = new ScreenBridge(s -> {
            if (consoleOpen && bridge == me[0]) showText(s);
        });
        me[0] = b;
        bridge = b;
        new Thread(null, () -> {
            int code;
            try {
                PyObject result = Python.getInstance().getModule("batrun")
                        .callAttr("run", script.getPath(), args, b);
                code = result.toInt();
            } catch (Throwable e) {
                b.write("\n" + e + "\n");
                code = 1;
            }
            final int rc = code;
            runOnUiThread(() -> finished(b, rc));
        }, "python", 16L << 20).start();
    }

    private void finished(ScreenBridge b, int code) {
        running = false;
        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        if (!consoleOpen) return;
        boolean stopped = b.isCancelled();
        set(status, stopped ? "Зупинено" : code == 0 ? "Готово" : "Завершено з кодом " + code,
                stopped ? YELLOW : code == 0 ? GREEN : RED);
        set(stopButton, "Ще раз", GREEN);
        inputBar.setVisibility(View.GONE);
        InputMethodManager imm = (InputMethodManager) getSystemService(INPUT_METHOD_SERVICE);
        imm.hideSoftInputFromWindow(scroll.getWindowToken(), 0);
    }

    private void stopOrRepeat() {
        if (running) stop();
        else run(lastScript, lastArgs);
    }

    private void stop() {
        set(status, "Зупиняю...", YELLOW);
        bridge.cancel();
        new Thread(() -> {
            try {
                Python.getInstance().getModule("batrun").callAttr("cancel");
            } catch (Exception ignored) {
                // скрипт побачить зупинку, коли наступного разу щось надрукує
            }
        }).start();
    }

    @Override
    public void onBackPressed() {
        if (consoleOpen) {
            if (running) {
                toast("Скрипт ще працює. Спершу натисни «Зупинити».");
                return;
            }
            showFiles();
        } else if (ready && folder != null && parent() != folder) {
            open(parent());
        } else {
            super.onBackPressed();
        }
    }

    // ------------------------------------------------------------ дрібниці

    private LinearLayout column() {
        LinearLayout l = new LinearLayout(this);
        l.setOrientation(LinearLayout.VERTICAL);
        l.setBackgroundColor(BG);
        return l;
    }

    private TextView label(String s, int size, int color) {
        TextView t = new TextView(this);
        t.setTextSize(size);
        set(t, s, color);
        return t;
    }

    private static void set(TextView t, String s, int color) {
        t.setText(s);
        t.setTextColor(color);
    }

    private TextView button(String s, int color, View.OnClickListener click) {
        TextView t = label(s, 15, color);
        t.setTypeface(Typeface.DEFAULT_BOLD);
        t.setGravity(Gravity.CENTER);
        t.setPadding(dp(12), 0, dp(12), 0);
        GradientDrawable mask = new GradientDrawable();
        mask.setColor(Color.WHITE);
        mask.setCornerRadius(dp(8));
        t.setBackground(new android.graphics.drawable.RippleDrawable(
                android.content.res.ColorStateList.valueOf(0x33FFFFFF), null, mask));
        t.setOnClickListener(click);
        return t;
    }

    private void toast(String s) {
        Toast.makeText(this, s, Toast.LENGTH_LONG).show();
    }

    private int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    private static String human(long n) {
        if (n < 1024) return n + " Б";
        if (n < 1024 * 1024) return n / 1024 + " КБ";
        return String.format(Locale.ROOT, "%.1f МБ", n / 1048576.0);
    }
}
