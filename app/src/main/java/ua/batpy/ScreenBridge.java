package ua.batpy;

import android.os.Handler;
import android.os.Looper;

import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;

/** Зв'язок між Python і екраном. Методи викликає batrun.py. */
public class ScreenBridge {
    private static final int MAX = 60000;

    public interface Listener {
        void onText(String text);
    }

    private final StringBuilder text = new StringBuilder();
    private final LinkedBlockingQueue<String> input = new LinkedBlockingQueue<>();
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final Listener listener;
    private boolean pendingCr;
    private boolean scheduled;
    private volatile boolean cancelled;

    public ScreenBridge(Listener listener) {
        this.listener = listener;
    }

    public synchronized void write(String s) {
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (pendingCr && c != '\n') {
                // \r повертає на початок рядка: так малюють індикатори прогресу
                text.setLength(text.lastIndexOf("\n") + 1);
            }
            pendingCr = c == '\r';
            if (!pendingCr) text.append(c);
        }
        if (text.length() > MAX * 2) text.delete(0, text.length() - MAX);
        schedule();
    }

    public synchronized void clear() {
        text.setLength(0);
        pendingCr = false;
        schedule();
    }

    /** Чекає, поки користувач введе рядок. null означає, що скрипт зупинили. */
    public String readLine() throws InterruptedException {
        while (!cancelled) {
            String line = input.poll(200, TimeUnit.MILLISECONDS);
            if (line != null) return line;
        }
        return null;
    }

    public boolean isCancelled() {
        return cancelled;
    }

    void enter(String line) {
        write(line + "\n");
        input.add(line);
    }

    void cancel() {
        cancelled = true;
    }

    synchronized String getText() {
        return text.toString();
    }

    private void schedule() {
        if (scheduled) return;
        scheduled = true;
        ui.postDelayed(() -> {
            String now;
            synchronized (this) {
                scheduled = false;
                now = text.length() > MAX ? text.substring(text.length() - MAX) : text.toString();
            }
            listener.onText(now);
        }, 80);
    }
}
