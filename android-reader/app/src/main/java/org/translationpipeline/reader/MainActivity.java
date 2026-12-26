package org.translationpipeline.reader;

import android.app.Activity;
import android.graphics.Point;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.view.WindowInsets;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;

public final class MainActivity extends Activity {
    private static final String LOCAL_ASSETS = "file:///android_asset/";
    private WebView reader;
    private int statusBarInsetPx;
    private int navigationBarBottomInsetPx;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        reader = new WebView(this);
        reader.getSettings().setJavaScriptEnabled(true);
        reader.getSettings().setDomStorageEnabled(true);
        reader.setOverScrollMode(WebView.OVER_SCROLL_IF_CONTENT_SCROLLS);
        reader.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                String url = request.getUrl().toString();
                return !url.startsWith(LOCAL_ASSETS) || url.startsWith(LOCAL_ASSETS + "translation");
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                applyReaderTopInset();
            }
        });
        setContentView(reader);
        View decor = getWindow().getDecorView();
        decor.setOnApplyWindowInsetsListener((view, insets) -> {
            statusBarInsetPx = Build.VERSION.SDK_INT >= Build.VERSION_CODES.R
                    ? insets.getInsets(WindowInsets.Type.statusBars()).top
                    : insets.getSystemWindowInsetTop();
            navigationBarBottomInsetPx = Build.VERSION.SDK_INT >= Build.VERSION_CODES.R
                    ? insets.getInsets(WindowInsets.Type.navigationBars()).bottom
                    : insets.getSystemWindowInsetBottom();
            applyReaderTopInset();
            return insets;
        });
        decor.requestApplyInsets();
        reader.loadUrl(LOCAL_ASSETS + "index.html");
    }

    private void applyReaderTopInset() {
        if (reader == null) return;
        reader.post(() -> {
            if (reader == null || reader.getUrl() == null) return;
            int[] readerLocation = new int[2];
            int[] windowLocation = new int[2];
            reader.getLocationOnScreen(readerLocation);
            getWindow().getDecorView().getLocationOnScreen(windowLocation);
            int readerTopInWindowPx = readerLocation[1] - windowLocation[1];
            int topGapPx = Math.max(0, statusBarInsetPx - readerTopInWindowPx);
            int topGapCssPx = Math.round(topGapPx / getResources().getDisplayMetrics().density);
            Point displaySize = new Point();
            getWindowManager().getDefaultDisplay().getRealSize(displaySize);
            int readerBottomScreenPx = readerLocation[1] + reader.getHeight();
            int navigationBarTopScreenPx = displaySize.y - navigationBarBottomInsetPx;
            int bottomGapPx = Math.max(0, readerBottomScreenPx - navigationBarTopScreenPx);
            int bottomGapCssPx = Math.round(bottomGapPx / getResources().getDisplayMetrics().density);
            String script = "if(document.body){document.body.style.setProperty(" +
                    "'--reader-top-gap','" + topGapCssPx + "px');document.body.style.setProperty(" +
                    "'--reader-bottom-gap','" + bottomGapCssPx + "px')}";
            reader.evaluateJavascript(script, null);
        });
    }

    @Override
    public void onBackPressed() {
        if (reader != null && reader.canGoBack()) {
            reader.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onDestroy() {
        if (reader != null) {
            reader.destroy();
            reader = null;
        }
        super.onDestroy();
    }
}
