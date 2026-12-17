package com.lumen.notes;

import android.app.Activity;
import android.os.Bundle;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.Toast;
import com.lumen.notes.a.a;
import com.lumen.notes.a.c;

public class MainActivity extends Activity {
    private c b;

    @Override
    protected void onCreate(Bundle s) {
        super.onCreate(s);
        final String p = getPackageName();
        b = new c(p);
        LinearLayout l = new LinearLayout(this);
        l.setOrientation(LinearLayout.VERTICAL);
        final EditText e = new EditText(this);
        e.setHint(R.string.unlock_hint);
        Button k = new Button(this);
        k.setText("OK");
        k.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                boolean ok = a.a(p, e.getText().toString().trim());
                Toast.makeText(MainActivity.this, ok ? R.string.unlock_ok : R.string.unlock_bad, Toast.LENGTH_SHORT).show();
                if (ok) b.a("pro");
            }
        });
        l.addView(e);
        l.addView(k);
        setContentView(l);
    }
}
