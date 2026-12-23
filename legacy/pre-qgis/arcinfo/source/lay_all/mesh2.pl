open(IN,"mesh2.lst") || die "Can't open mesh2.lst\n";
open(GEN1,">mesh1.gen") || die "can't open mesh1.gen\n";
open(CSV1,">mesh1.csv") || die "can't open mesh1.csv\n";
open(GEN2,">mesh2.gen") || die "can't open mesh2.gen\n";
open(CSV2,">mesh2.csv") || die "can't open mesh2.csv\n";
$count=1;
while(<IN>){
	s/\s+$//;
	$mmm=substr($_,0,4);
	$mesh1{$mmm}=1;
	$x1=substr($_,2,2);
	$x2=substr($_,5,1);
	$y1=substr($_,0,2);
	$y2=substr($_,4,1);
	$xmin=($x1+100)+($x2*450/3600);
	$ymin=($y1*40/60)+($y2*300/3600);
	$xmax=$xmin+(450/3600);
	$ymax=$ymin+(300/3600);
	$xcen=$xmin+(225/3600);
	$ycen=$ymin+(150/3600);
	print GEN2 "$count,$xcen,$ycen\n";
	print GEN2 "$xmin,$ymin\n";
	print GEN2 "$xmin,$ymax\n";
	print GEN2 "$xmax,$ymax\n";
	print GEN2 "$xmax,$ymin\n";
	print GEN2 "$xmin,$ymin\n";
	print GEN2 "end\n";
	$m1=substr($_,0,4);
	$m2=substr($_,4,2);
	print CSV2 "$count,$_,$m1,$m2\n";
	$count++;
}
print GEN2 "end\n";

$count=1;
foreach $key (sort(keys(%mesh1))){
	$x1=substr($key,2,2);
	$y1=substr($key,0,2);
	$xmin=($x1+100);
	$ymin=($y1*40/60);
	$xmax=$xmin+1;
	$ymax=$ymin+(40/60);
	$xcen=$xmin+0.5;
	$ycen=$ymin+(20/60);
	print GEN1 "$count,$xcen,$ycen\n";
	print GEN1 "$xmin,$ymin\n";
	print GEN1 "$xmin,$ymax\n";
	print GEN1 "$xmax,$ymax\n";
	print GEN1 "$xmax,$ymin\n";
	print GEN1 "$xmin,$ymin\n";
	print GEN1 "end\n";
	print CSV1 "$count,$key\n";
	$count++;
}
print GEN1 "end\n";
